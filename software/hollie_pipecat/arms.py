"""Safe voice presets for Hollie's follower arm (rest, wave, stop, status).

Runs motion in an isolated `~/hollie-lerobot/bin/python` subprocess so `hollie_pipecat` stays independent of LeRobot
and `stop` can halt any motion immediately. Never moves if the arm is uncalibrated, missing, or busy with another script.
"""
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time

DEFAULT_PORT = '/dev/cu.usbmodem5B790301831'
DEFAULT_ARM_ID = 'xlerobot_follower_left'
DEFAULT_PYTHON = Path.home() / 'hollie-lerobot' / 'bin' / 'python'
ACTIONS = ('wave', 'rest', 'stop', 'status')


class ArmController:
    """Manages safe voice-triggered presets on the follower arm."""

    def __init__(self, port=DEFAULT_PORT, arm_id=DEFAULT_ARM_ID, lerobot_python=DEFAULT_PYTHON,
                 popen=subprocess.Popen, port_exists=None, busy_check=None):
        self.port = str(port)
        self.arm_id = str(arm_id)
        self.lerobot_python = Path(lerobot_python)
        self._popen = popen
        self._port_exists = port_exists or (lambda p: Path(p).exists())
        self._busy_check = busy_check or self._default_busy
        self._lock = threading.Lock()
        self._proc = None
        self._active_action = ''

    def _default_busy(self):
        try:
            out = subprocess.check_output(['lsof', self.port], text=True, stderr=subprocess.DEVNULL, timeout=2)
            return bool(out.strip())
        except Exception:
            return False

    def _running(self):
        return self._proc is not None and self._proc.poll() is None

    def status(self, lang='en'):
        connected = self._port_exists(self.port)
        if not connected:
            return '机械臂没有连接。' if lang == 'zh' else 'My arm is not connected right now.'
        with self._lock:
            if self._running():
                act = self._active_action or 'moving'
                return f'机械臂正在执行{act}动作。' if lang == 'zh' else f'My arm is currently running {act}.'
        if self._busy_check():
            return '机械臂正被其他程序占用。' if lang == 'zh' else 'My arm is busy with another script right now.'
        if not self.lerobot_python.exists():
            return '机械臂已连接，但控制环境还没准备好。' if lang == 'zh' else 'My arm is plugged in, but the arm runtime is missing.'
        return '机械臂已连接，处于待命状态。' if lang == 'zh' else 'My arm is connected and ready.'

    def stop(self, lang='en'):
        with self._lock:
            proc = self._proc
            self._proc = None
            self._active_action = ''
        if proc is not None and proc.poll() is None:
            try:
                proc.send_signal(signal.SIGTERM)
                proc.wait(timeout=4)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            return '机械臂已经停下了。' if lang == 'zh' else 'Stopped my arm.'
        return '机械臂现在本来就是停着的。' if lang == 'zh' else "My arm isn't moving right now."

    def run(self, action, woken=True, lang='en'):
        act = str(action or '').strip().lower()
        if act == 'status':
            return self.status(lang=lang)
        if act == 'stop':
            return self.stop(lang=lang)
        if act not in ('wave', 'rest'):
            return '目前机械臂只支持挥手、复位和停止。' if lang == 'zh' else 'I can only wave, rest, or stop my arm.'
        if not woken:
            return '这个要先叫一声“Hey Hollie”。' if lang == 'zh' else 'Say "Hey Hollie" first before moving my arm.'
        if not self._port_exists(self.port):
            return '机械臂没有连接。' if lang == 'zh' else 'My arm is not connected right now.'
        if not self.lerobot_python.exists():
            return '机械臂控制环境还没准备好。' if lang == 'zh' else "My arm runtime isn't installed."
        with self._lock:
            if self._running():
                return '机械臂正在动作，请先等一下或让我停下。' if lang == 'zh' else 'My arm is already moving.'
            if self._busy_check():
                return '机械臂正被其他程序占用，我先不动它。' if lang == 'zh' else 'My arm is busy with another script, so I will not move it.'
            self._proc = self._popen(
                [str(self.lerobot_python), str(Path(__file__).resolve()), act, self.port, self.arm_id],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            self._active_action = act
        if act == 'wave':
            return '好的，挥挥手！' if lang == 'zh' else 'Waving hello!'
        return '好的，正在把机械臂放回待命位置。' if lang == 'zh' else 'Moving my arm to its rest pose.'


def _run_hardware_preset(action, port, arm_id):  # pragma: no cover - runs only on real SO-ARM101 hardware
    from lerobot.robots.so_follower import SOFollower, SOFollowerRobotConfig

    stop_flag = {'stop': False}

    def _on_term(_sig, _frame):
        stop_flag['stop'] = True

    signal.signal(signal.SIGTERM, _on_term)
    signal.signal(signal.SIGINT, _on_term)

    joints = ('shoulder_pan', 'shoulder_lift', 'elbow_flex', 'wrist_flex', 'wrist_roll', 'gripper')
    rest_pose = {'shoulder_pan': 0.0, 'shoulder_lift': 0.0, 'elbow_flex': 0.0,
                 'wrist_flex': 0.0, 'wrist_roll': 0.0, 'gripper': 50.0}

    robot = SOFollower(SOFollowerRobotConfig(port=port, id=arm_id))
    robot.bus.connect()
    if not robot.bus.is_calibrated:
        robot.bus.disconnect(disable_torque=True)
        sys.exit('arm not calibrated')
    raw = robot.bus.sync_read('Present_Position', normalize=False)
    robot.bus.disable_torque()
    robot.bus.sync_write('Goal_Position', raw, normalize=False)
    robot.bus.disconnect(disable_torque=False)
    robot.connect(calibrate=False)

    def present():
        obs = robot.get_observation()
        return {m: float(obs[f'{m}.pos']) for m in joints}

    def move_to(goal, duration_s=3.5, hz=30, max_lag=25.0):
        start = present()
        steps = max(1, int(duration_s * hz))
        for i in range(1, steps + 1):
            if stop_flag['stop']:
                return False
            a = i / steps
            target = {m: start[m] + (goal[m] - start[m]) * a for m in joints}
            robot.send_action({f'{m}.pos': v for m, v in target.items()})
            time.sleep(1.0 / hz)
            if i % 15 == 0:
                now = present()
                if any(abs(target[m] - now[m]) > max_lag for m in joints):
                    robot.send_action({f'{m}.pos': v for m, v in now.items()})
                    return False
        return True

    try:
        origin = present()
        if action == 'rest':
            move_to(rest_pose, duration_s=4.0)
        elif action == 'wave':
            wave_mid = dict(rest_pose, elbow_flex=-25.0, wrist_flex=-15.0)
            wave_left = dict(wave_mid, wrist_roll=-25.0)
            wave_right = dict(wave_mid, wrist_roll=25.0)
            if move_to(wave_mid, duration_s=3.0):
                for _ in range(2):
                    if not move_to(wave_left, duration_s=0.9) or not move_to(wave_right, duration_s=0.9):
                        break
                move_to(origin, duration_s=3.0)
    finally:
        try:
            robot.bus.disable_torque()
        except Exception:
            pass
        try:
            robot.disconnect()
        except Exception:
            pass


if __name__ == '__main__':  # pragma: no cover
    if len(sys.argv) >= 4:
        _run_hardware_preset(sys.argv[1], sys.argv[2], sys.argv[3])
