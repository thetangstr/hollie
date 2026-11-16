"""Explicitly approved household facts, read-only from the family profile."""
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess


class ContextError(RuntimeError):
    pass


@dataclass(frozen=True)
class ContextSnapshot:
    text: str
    source_hash: str
    fetched_at: str


def hermes_family_source():
    home=Path.home()
    root=home/'.hermes/hermes-agent'
    source=home/'.hermes/profiles/family'
    code=('import json; from tools.memory_tool import MemoryStore; '
          's=MemoryStore(); s.load_from_disk(); '
          'print(json.dumps({k:s.format_for_system_prompt(k) for k in ("memory","user")}))')
    env=dict(os.environ,HERMES_HOME=str(source),PYTHONPATH=str(root))
    # Never print the whole source, stderr, raw dialogue or credential files.
    try:
        p=subprocess.run([str(root/'venv/bin/python'),'-c',code],cwd=root,env=env,
                         text=True,capture_output=True,timeout=5)
        if p.returncode:raise ContextError('Family context formatter unavailable.')
        return json.loads(p.stdout)
    except (OSError,ValueError,subprocess.TimeoutExpired):
        raise ContextError('Family context formatter unavailable.') from None


class FamilyContext:
    def __init__(self,approval_file,source=hermes_family_source):
        self.approval_file=Path(approval_file)
        self.source=source

    def export(self):
        now=datetime.now(timezone.utc).isoformat()
        if not self.approval_file.exists():return ContextSnapshot('','',now)
        try:
            approval=json.loads(self.approval_file.read_text())
            facts=approval['facts']
            if not isinstance(facts,list):raise ValueError()
            if not facts:return ContextSnapshot('','',now)
            if len(facts)>40:raise ValueError()
            sources=self.source()
            selected=[]
            for fact in facts:
                name,text=fact['source'],fact['text']
                if name not in ('memory','user') or not isinstance(text,str) or not 0<len(text)<=500:
                    raise ValueError()
                if text not in sources.get(name,''):raise ContextError('Approved family fact changed; review its export.')
                selected.append(''.join(c for c in text if c in '\n\t' or ord(c)>=32))
            rendered=json.dumps({'household_facts':selected},ensure_ascii=False)
            return ContextSnapshot(rendered,hashlib.sha256(rendered.encode()).hexdigest(),now)
        except ContextError:raise
        except (OSError,ValueError,KeyError,TypeError,AttributeError):
            raise ContextError('Approved household context is unavailable or malformed.') from None
