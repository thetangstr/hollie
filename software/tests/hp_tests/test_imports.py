import unittest


class ImportTests(unittest.TestCase):
    def test_pipecat_pinned(self):
        import pipecat
        self.assertEqual(pipecat.__version__, '1.15.0')

    def test_smart_turn_loads(self):
        from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3
        LocalSmartTurnAnalyzerV3()  # the ONNX model ships in the wheel: no network

    def test_aec_imports(self):
        import pywebrtc_audio  # noqa: F401

    def test_package_imports(self):
        import hollie_pipecat  # noqa: F401
