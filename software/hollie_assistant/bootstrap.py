"""Provision/attest only Hollie's new profile; never start existing gateways."""
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys

from .config import private_write,read_secret

RAW_TOOL='mcp_hollie_calendar_family_calendar_today'


class BootstrapError(RuntimeError):
    pass


def verify_names(names):
    if sorted(names)!=[RAW_TOOL]:raise BootstrapError('Resolved tools are not exactly the read-only Family calendar tool.')


def initialize(settings,config_path,hermes_root,software_root):
    settings.validate()
    profile=settings.profile_home
    marker=profile/'hollie-assistant-owner.json'
    if profile.exists() and any(profile.iterdir()) and not marker.exists():
        raise BootstrapError('Existing unowned profile will not be modified.')
    profile.mkdir(parents=True,exist_ok=True,mode=0o700)
    os.chmod(profile,0o700)
    if not marker.exists():
        private_write(marker,json.dumps({'application':'hollie_assistant','schema':1}))
    for name in ['api.key','proxy.key']:
        path=profile/'secrets'/name
        if not path.exists():private_write(path,secrets.token_urlsafe(32))
        read_secret(path)
    if not Path(config_path).exists():
        data={k:str(v) if isinstance(v,Path) else v for k,v in asdict(settings).items()}
        private_write(config_path,json.dumps(data,indent=2))
    if (profile/'config.yaml').exists():return
    python=str(Path(hermes_root)/'venv/bin/python')
    # JSON is accepted by the installed Hermes YAML loader. Real keys never enter the repository.
    cfg={'model':{'provider':'custom:hollie','default':settings.model,'max_tokens':512},
         'custom_providers':[{'name':'hollie','base_url':'http://127.0.0.1:8791/v1',
             'key_env':'HOLLIE_MODEL_API_KEY','api_mode':'chat_completions','model':settings.model,'max_output_tokens':512}],
         'agent':{'max_turns':3,'disabled_toolsets':[]},
         'memory':{'memory_enabled':False,'user_profile_enabled':False,'provider':''},
         'platforms':{'api_server':{'enabled':True,'extra':{'host':'127.0.0.1','port':8790,
             'key':read_secret(settings.api_key_file)}}},
         'platform_toolsets':{'api_server':['hollie_calendar']},
         'mcp_servers':{'hollie_calendar':{'command':python,
             'args':['-m','hollie_assistant.calendar_server','--config',str(Path(config_path).resolve())],
             'env':{'PYTHONPATH':str(Path(software_root).resolve()),'HERMES_HOME':str(profile.resolve())},
             'tools':{'include':['family_calendar_today']}}}}
    private_write(profile/'config.yaml',json.dumps(cfg,indent=2))
    private_write(profile/'.env','HOLLIE_MODEL_API_KEY='+read_secret(profile/'secrets/proxy.key')+'\n')
    private_write(profile/'approved-context.json',json.dumps({'facts':[]},indent=2))


def attest(settings,hermes_root):
    """Starts only the new local MCP server to resolve tools; no Calendar/model call."""
    if Path(os.environ.get('HERMES_HOME','')).resolve()!=settings.profile_home.resolve():
        raise BootstrapError('Attestation must run inside the dedicated Hollie profile environment.')
    root=Path(hermes_root).resolve()
    sys.path.insert(0,str(root))
    path=settings.profile_home/'config.yaml'
    cfg=json.loads(path.read_text())
    if set(cfg.get('mcp_servers',{}))!={'hollie_calendar'}:raise BootstrapError('Unexpected MCP configuration.')
    from model_tools import registry,get_tool_definitions
    from tools.mcp_tool import register_mcp_servers,shutdown_mcp_servers
    from hermes_cli.tools_config import _get_platform_tools
    try:
        register_mcp_servers(cfg['mcp_servers'])
        owner=registry.get_toolset_for_tool(RAW_TOOL)
        if not owner:raise BootstrapError('Calendar MCP tool failed to register.')
        disabled=set(registry.get_registered_toolset_names())-{owner}
        disabled.update(_get_platform_tools(cfg,'api_server')-{'hollie_calendar',owner})
        cfg['agent']['disabled_toolsets']=sorted(disabled)
        private_write(path,json.dumps(cfg,indent=2))
        enabled=sorted(_get_platform_tools(cfg,'api_server'))
        schemas=get_tool_definitions(enabled_toolsets=enabled,disabled_toolsets=cfg['agent']['disabled_toolsets'],
                                    quiet_mode=True,skip_tool_search_assembly=True)
        names=sorted(s['function']['name'] for s in schemas)
        verify_names(names)
        manifest={'attested':True,'profile_home':str(settings.profile_home.resolve()),
            'agent_url':settings.agent_url,'model':settings.model,'tools':['family_calendar_today'],
            'actual_tools':names,'config_sha256':hashlib.sha256(path.read_bytes()).hexdigest()}
        private_write(settings.inventory_file,json.dumps(manifest,indent=2))
        return manifest
    finally:shutdown_mcp_servers()
