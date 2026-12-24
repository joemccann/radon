"""Maintenance must preserve an idle, working reviewer and its pinned SDK pair."""
import importlib.util
import json
from pathlib import Path
import pytest

SPEC = importlib.util.spec_from_file_location('toolchain', Path(__file__).parents[1] / 'nightly_toolchain_update.py')
toolchain = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(toolchain)


def test_manifest_pins_both_codex_packages():
    policy = {'deepsec': '2.3.8', 'codex': '0.162.1'}
    got = toolchain.package_manifest(policy)
    assert got['dependencies'] == {'deepsec': '2.3.8'}
    assert got['overrides'] == {'@openai/codex': '0.162.1', '@openai/codex-sdk': '0.162.1'}


@pytest.mark.parametrize('version', ['latest', '^0.162.1', '0.162.1;touch /tmp/x', '../package'])
def test_mutable_or_nonversion_pin_refused(version):
    with pytest.raises(ValueError):
        toolchain.package_manifest({'deepsec': '2.3.8', 'codex': version})


def test_active_or_unknown_runner_defers_update():
    assert toolchain.runners_idle('state = not running\n')
    assert not toolchain.runners_idle('state = running\n')
    assert not toolchain.runners_idle('could not find service')


def test_model_cli_update_command_is_retired():
    assert not hasattr(toolchain, 'codex_update_command')
    assert toolchain.update_native() == [{'tool': 'model-clients', 'status': 'managed-by-gateway-ci'}]


def test_promotion_keeps_original_for_rollback(tmp_path):
    workspace = tmp_path / 'workspace'; workspace.mkdir()
    stage = tmp_path / 'stage'; stage.mkdir()
    for name in toolchain.PACKAGE_PATHS:
        if name == 'node_modules':
            (workspace / name).mkdir(); (stage / name).mkdir()
            (workspace / name / 'old').touch(); (stage / name / 'new').touch()
        else:
            (workspace / name).write_text('old'); (stage / name).write_text('new')
    backup = toolchain.promote(workspace, stage)
    assert (workspace / 'node_modules/new').exists()
    toolchain.rollback(workspace, backup)
    assert (workspace / 'node_modules/old').exists()
    assert (workspace / 'package.json').read_text() == 'old'


def test_failed_promotion_restores_all_originals(tmp_path, monkeypatch):
    workspace = tmp_path / 'workspace'; workspace.mkdir()
    stage = tmp_path / 'stage'; stage.mkdir()
    for name in toolchain.PACKAGE_PATHS:
        (workspace / name).mkdir() if name == 'node_modules' else (workspace / name).write_text('old')
        (stage / name).mkdir() if name == 'node_modules' else (stage / name).write_text('new')
    real = Path.rename
    def fail_once(self, target):
        if self == stage / 'package-lock.json':
            raise OSError('fixture promotion failure')
        return real(self, target)
    monkeypatch.setattr(Path, 'rename', fail_once)
    with pytest.raises(OSError):
        toolchain.promote(workspace, stage)
    assert (workspace / 'package.json').read_text() == 'old'
    assert (workspace / 'package-lock.json').read_text() == 'old'
    assert (workspace / 'node_modules').is_dir()


def test_clean_environment_drops_provider_and_node_injection(monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY', 'fixture')
    monkeypatch.setenv('NODE_OPTIONS', '--require=untrusted')
    assert 'OPENAI_API_KEY' not in toolchain.clean_environment()
    assert 'NODE_OPTIONS' not in toolchain.clean_environment()


def test_stage_uses_only_reviewed_lockfile(tmp_path, monkeypatch):
    package = tmp_path / 'reviewed'; package.mkdir()
    policy = {'deepsec': '2.3.8', 'codex': '0.162.1'}
    (package / 'package.json').write_text(json.dumps(toolchain.package_manifest(policy)))
    (package / 'package-lock.json').write_text('{"lockfileVersion":3}')
    calls = []
    monkeypatch.setattr(toolchain, 'run', lambda args, **kw: calls.append(args) or '')
    monkeypatch.setattr(toolchain, 'smoke', lambda *args, **kw: None)
    stage = toolchain.stage_release(tmp_path / 'releases', policy, package)
    assert calls == [['/opt/homebrew/bin/npm', 'ci', '--ignore-scripts', '--no-audit', '--no-fund']]
    assert (stage / 'package-lock.json').read_text() == '{"lockfileVersion":3}'
    assert json.loads((stage / 'verified.json').read_text())['lock_sha256']


def test_stage_refuses_policy_manifest_drift_before_install(tmp_path, monkeypatch):
    package = tmp_path / 'reviewed'; package.mkdir()
    (package / 'package.json').write_text('{}')
    calls = []
    monkeypatch.setattr(toolchain, 'run', lambda args, **kw: calls.append(args))
    with pytest.raises(RuntimeError, match='manifest differs'):
        toolchain.stage_release(tmp_path / 'releases', {'deepsec':'2.3.8','codex':'0.162.1'}, package)
    assert calls == []


def test_desktop_defers_only_busy_tool(monkeypatch):
    calls=[]
    monkeypatch.setattr(toolchain, 'tool_busy', lambda *a, **k: True)
    monkeypatch.setattr(toolchain, 'run', lambda args, **kw: calls.append(args) or ('codex' if args[1:]==['list','--cask'] else ''))
    assert toolchain.update_desktop({'desktop_casks': {'codex': None}}) == [{'tool':'codex','status':'managed-by-gateway-ci'}]
    assert not any('upgrade' in x for x in calls)


def test_desktop_codex_updates_homebrew_owner(monkeypatch):
    monkeypatch.setattr(toolchain, 'tool_busy', lambda *a, **kw: False)
    calls = []
    def fake_run(args, **kw):
        calls.append(args)
        return 'codex' if args[1:] == ['list', '--cask'] else ''
    monkeypatch.setattr(toolchain, 'run', fake_run)
    assert toolchain.update_desktop({'desktop_casks': {'codex': None}})[0]['status'] == 'managed-by-gateway-ci'
    assert ['/opt/homebrew/bin/brew', 'upgrade', '--cask', 'codex'] not in calls
    assert all('npm' not in str(x) for x in calls)


def test_missing_app_manager_does_not_claim_update(monkeypatch):
    monkeypatch.setattr(toolchain, 'tool_busy', lambda *a, **kw: False)
    monkeypatch.setattr(toolchain, 'run', lambda *a, **k: '')
    assert toolchain.update_desktop({'desktop_casks': {'codex': None}}) == [{'tool': 'codex', 'status': 'managed-by-gateway-ci'}]


def test_automatic_policy_accepts_forward_stable_pair_only():
    base = {'deepsec':'2.3.8','codex':'0.162.1','smoke_model':'gpt-6.1-sol','automatic_stable_updates':True}
    assert toolchain.candidate_allowed(dict(base, deepsec='2.4.0'), base)
    assert not toolchain.candidate_allowed(dict(base, codex='0.163.0'), base)
    assert not toolchain.candidate_allowed(dict(base, deepsec='3.0.0'), base)
    assert not toolchain.candidate_allowed(dict(base, codex='0.145.0'), base)
    assert not toolchain.candidate_allowed(dict(base, codex='latest'), base)
    assert not toolchain.candidate_allowed(dict(base, smoke_model='unapproved'), base)
    assert not toolchain.candidate_allowed(dict(base, codex='0.163.0'), dict(base,automatic_stable_updates=False))


def test_resolver_requires_matching_published_sdk(monkeypatch):
    calls=[]
    def fake(args, **kwargs):
        calls.append(args)
        return '2.3.9' if args[2] == 'deepsec' else '0.163.0'
    monkeypatch.setattr(toolchain,'run',fake)
    got=toolchain.resolved_policy({'deepsec':'2.3.8','codex':'0.162.1'})
    assert got == {'deepsec':'2.3.9','codex':'0.162.1'}
    assert len(calls) == 1 and calls[0][2] == 'deepsec'
    assert all('--registry=https://registry.npmjs.org' in args for args in calls)


@pytest.mark.parametrize('version',['latest','3.0.0','2.3.7'])
def test_resolver_refuses_downgrade_or_unreviewed_major(monkeypatch,version):
    monkeypatch.setattr(toolchain,'run',lambda *a,**k:version)
    with pytest.raises(RuntimeError):
        toolchain.resolved_policy({'deepsec':'2.3.8','codex':'0.162.1'})


def test_private_ensure_refuses_operator_workspace_before_network(tmp_path, monkeypatch):
    monkeypatch.setattr(toolchain, 'run', lambda *a, **k: pytest.fail('scope must be checked first'))
    with pytest.raises(RuntimeError, match='dedicated bot runner'):
        toolchain.require_owned_deepsec(tmp_path)


def test_private_ensure_promotes_only_smoked_candidate_and_preserves_external_rollback(tmp_path, monkeypatch):
    state = tmp_path / 'state'; state.mkdir()
    workspace = tmp_path / 'clone/.deepsec'; workspace.mkdir(parents=True)
    for name in toolchain.PACKAGE_PATHS:
        (workspace/name).mkdir() if name == 'node_modules' else (workspace/name).write_text('old')
    monkeypatch.setattr(toolchain, 'require_owned_deepsec', lambda w: state)
    attempts=[]
    def smoke(path, policy, **kw):
        attempts.append(path)
        if path == workspace and len(attempts) == 1: raise RuntimeError('old reviewer fails')
    monkeypatch.setattr(toolchain, 'smoke', smoke)
    def stage(root, policy, package):
        stage=root/'candidate';stage.mkdir(parents=True)
        for name in toolchain.PACKAGE_PATHS:
            (stage/name).mkdir() if name == 'node_modules' else (stage/name).write_text('new')
        smoke(stage,policy,inference=True)
        return stage
    monkeypatch.setattr(toolchain, 'stage_release', stage)
    result=toolchain.ensure_deepsec(workspace,{'deepsec':'2.3.8','codex':'0.162.1'},tmp_path)
    assert result['status'] == 'reviewer-recovered'
    assert Path(result['backup']).parent == state/'toolchain-rollback'
    assert (workspace/'package.json').read_text() == 'new'
    assert attempts[0] == workspace and attempts[-1] == workspace


def test_private_ensure_failed_postpromotion_smoke_rolls_back(tmp_path, monkeypatch):
    state=tmp_path/'state';state.mkdir();workspace=tmp_path/'clone/.deepsec';workspace.mkdir(parents=True)
    for name in toolchain.PACKAGE_PATHS:
        (workspace/name).mkdir() if name=='node_modules' else (workspace/name).write_text('old')
    monkeypatch.setattr(toolchain,'require_owned_deepsec',lambda w:state)
    def smoke(path,*a,**k):
        if path == workspace: raise RuntimeError('fixture reviewer failed')
    monkeypatch.setattr(toolchain,'smoke',smoke)
    def stage(root,*a):
        out=root/'candidate';out.mkdir(parents=True)
        for name in toolchain.PACKAGE_PATHS:
            (out/name).mkdir() if name=='node_modules' else (out/name).write_text('new')
        return out
    monkeypatch.setattr(toolchain,'stage_release',stage)
    with pytest.raises(RuntimeError,match='fixture reviewer failed'):
        toolchain.ensure_deepsec(workspace,{'deepsec':'2.3.8','codex':'0.162.1'},tmp_path)
    assert (workspace/'package.json').read_text() == 'old'


def test_managed_codex_daemon_does_not_block_shared_cli_update(monkeypatch):
    monkeypatch.setattr(toolchain, 'run', lambda args, **k: '/Users/operator/.codex/packages/app-server-daemon/releases/0.163.0/bin/codex\n/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex' if args[0]=='/bin/ps' else 'state = not running')
    assert not toolchain.tool_busy('codex')


def test_active_shared_codex_does_not_block_unrelated_app(monkeypatch):
    def fake(args, **kw):
        if args[0]=='/bin/ps': return '/opt/homebrew/Caskroom/codex/0.162.1/bin/codex'
        if args[1:]==['list','--cask']: return 'codex\nobsidian'
        if args[0]=='/bin/launchctl': return 'state = not running'
        return ''
    calls=[]
    def capture(args,**kw): calls.append(args);return fake(args,**kw)
    monkeypatch.setattr(toolchain,'run',capture)
    result=toolchain.update_desktop({'desktop_casks':{'codex':None,'obsidian':'Obsidian.app'}})
    assert result == [{'tool':'codex','status':'managed-by-gateway-ci'},{'tool':'obsidian','status':'updated-or-current'}]
    assert ['/opt/homebrew/bin/brew','upgrade','--cask','obsidian'] in calls
    assert ['/opt/homebrew/bin/brew','upgrade','--cask','codex'] not in calls


def test_bot_native_action_never_invokes_homebrew(tmp_path,monkeypatch):
    import contextlib
    from types import SimpleNamespace
    home=tmp_path/'bot';home.mkdir();binary=home/'.local/bin/claude';binary.parent.mkdir(parents=True);binary.touch()
    monkeypatch.setattr(Path,'home',classmethod(lambda cls:home))
    monkeypatch.setattr(toolchain.pwd,'getpwuid',lambda uid:SimpleNamespace(pw_name='_radonbot',pw_dir=str(home)))
    gates=[]
    monkeypatch.setattr(toolchain,'maintenance_gate',lambda policy:gates.append(policy) or contextlib.nullcontext())
    monkeypatch.setattr(toolchain,'tool_busy',lambda *a,**k:False)
    monkeypatch.setattr(toolchain,'update_desktop',lambda *a:pytest.fail('bot native must not invoke Homebrew'))
    calls=[];monkeypatch.setattr(toolchain,'run',lambda args,**k:calls.append(args) or '')
    policy=tmp_path/'policy.json';policy.write_text('{}')
    assert toolchain.main(['native','--policy',str(policy),'--release-root',str(tmp_path/'state')])==0
    assert gates == [{}] and calls == []


def test_bot_native_refuses_operator_account_before_gate(tmp_path,monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(toolchain.pwd,'getpwuid',lambda uid:SimpleNamespace(pw_name='operator'))
    monkeypatch.setattr(toolchain,'maintenance_gate',lambda *a:pytest.fail('wrong account must refuse before gate'))
    with pytest.raises(RuntimeError,match='dedicated bot account'):
        toolchain.main(['native','--policy',str(tmp_path/'missing-policy')])


@pytest.mark.parametrize('status',['Logged in using API key: fixture-redacted','Not logged in','OAuth status unknown','Not logged in using ChatGPT',''])
def test_sdk_requires_verified_subscription_auth_class(status):
    with pytest.raises(RuntimeError,match='ChatGPT subscription'):
        toolchain.require_subscription_status(status)


def test_sdk_accepts_normal_chatgpt_status():
    toolchain.require_subscription_status('Logged in using ChatGPT\n')


POLICY={'deepsec':'2.3.8','codex':'0.162.1','smoke_model':'gpt-6.1-sol'}


def _sse(event):
    return 'data: ' + json.dumps(event) + '\n\n'


REVIEWER_STREAM = (
    _sse({'type': 'response.output_text.delta', 'delta': 'RADON_'})
    + _sse({'type': 'response.output_text.delta', 'delta': 'TOOLCHAIN_OK'})
    + _sse({'type': 'response.completed', 'response': {
        'status': 'completed', 'model': POLICY['smoke_model'],
        'usage': {'input_tokens': 8, 'output_tokens': 3},
    }})
)


def _installed(tmp_path):
    for package,version in [('deepsec','2.3.8'),('@openai/codex','0.162.1'),('@openai/codex-sdk','0.162.1')]:
        path=tmp_path/'node_modules'/package/'package.json';path.parent.mkdir(parents=True);path.write_text(json.dumps({'version':version}))


def _gateway(monkeypatch, seen, *, native=None, chat=None):
    from model_gateway import client
    def answer(operation,payload,**kw):
        seen.append((operation,payload))
        if operation=='native':
            return native if native is not None else {'status':200,'body':REVIEWER_STREAM,'content_type':'text/event-stream'}
        return chat if chat is not None else {'text':'RADON_TOOLCHAIN_OK'}
    monkeypatch.setattr(client,'request',answer)


def test_toolchain_inference_smoke_uses_only_gateway(tmp_path, monkeypatch):
    _installed(tmp_path)
    calls=[]
    monkeypatch.setattr(toolchain,'run',lambda args,**kw:calls.append(args) or 'codex-cli 0.162.1')
    seen=[]
    _gateway(monkeypatch, seen)
    toolchain.smoke(tmp_path,POLICY,inference=True)
    assert len(calls)==2 and all('--version' in command for command in calls)
    assert seen[0][0]=='chat'
    assert not any('login' in command or '/opt/homebrew/bin/node' in command for command in calls)


def test_inference_smoke_drives_the_reviewers_own_wire_path(tmp_path, monkeypatch):
    """Readiness must prove the reviewer's protocol, not only the chat route."""
    _installed(tmp_path)
    monkeypatch.setattr(toolchain,'run',lambda args,**kw:'codex-cli 0.162.1')
    seen=[]
    _gateway(monkeypatch, seen)
    toolchain.smoke(tmp_path,POLICY,inference=True)
    native=[payload for operation,payload in seen if operation=='native']
    assert len(native)==1, 'the smoke never exercised the reviewer native protocol'
    assert native[0]['protocol']=='responses' and native[0]['stream'] is True
    request=native[0]['request']
    assert request['model']==POLICY['smoke_model'] and request['stream'] is True
    assert request['store'] is False


@pytest.mark.parametrize('native',[
    {'status':503,'body':'','content_type':'application/json'},
    {'status':200,'body':'event: response.failed\ndata: {}\n\n','content_type':'text/event-stream'},
    {'status':200,'body':{'status':'completed'},'content_type':'application/json'},
    # The pre-fix happy path: the token sits in a done event, not a delta, and the turn never completes.
    {'status':200,'body':'event: response.output_text.done\ndata: {"text":"RADON_TOOLCHAIN_OK"}\n\n','content_type':'text/event-stream'},
])
def test_reviewer_path_failure_refuses_readiness(tmp_path, monkeypatch, native):
    """A working chat route must not report a reviewer that cannot answer."""
    _installed(tmp_path)
    monkeypatch.setattr(toolchain,'run',lambda args,**kw:'codex-cli 0.162.1')
    seen=[]
    _gateway(monkeypatch, seen, native=native)
    with pytest.raises(RuntimeError,match='reviewer'):
        toolchain.smoke(tmp_path,POLICY,inference=True)


def test_reviewer_path_refuses_a_completed_stream_that_only_echoes_the_prompt(tmp_path, monkeypatch):
    """The prompt contains the token. An echo is not the reviewer's answer."""
    _installed(tmp_path)
    monkeypatch.setattr(toolchain, 'run', lambda args, **kw: 'codex-cli 0.162.1')
    echo = 'data: ' + json.dumps({
        'type': 'response.completed',
        'response': {
            'status': 'completed',
            'model': POLICY['smoke_model'],
            'usage': {'input_tokens': 8, 'output_tokens': 0},
            'output': [],
            'instructions': toolchain.SMOKE_PROMPT,
        },
    }) + '\n\n'
    _gateway(monkeypatch, [], native={'status': 200, 'body': echo, 'content_type': 'text/event-stream'})
    with pytest.raises(RuntimeError, match='reviewer'):
        toolchain.smoke(tmp_path, POLICY, inference=True)


def test_reviewer_path_gateway_error_refuses_readiness(tmp_path, monkeypatch):
    from model_gateway.client import GatewayError
    _installed(tmp_path)
    monkeypatch.setattr(toolchain,'run',lambda args,**kw:'codex-cli 0.162.1')
    from model_gateway import client
    def answer(operation,payload,**kw):
        if operation=='native': raise GatewayError('unavailable')
        return {'text':'RADON_TOOLCHAIN_OK'}
    monkeypatch.setattr(client,'request',answer)
    with pytest.raises((RuntimeError,)):
        toolchain.smoke(tmp_path,POLICY,inference=True)


def test_stage_accepts_the_reviewed_manifest_committed_in_the_repository(tmp_path, monkeypatch):
    # The reviewed manifest, not a manifest the generator wrote, is what every
    # stage/recover/update path reads. Compare against the committed bytes.
    package = Path(toolchain.__file__).parent / 'runner/toolchain'
    policy = json.loads((Path(toolchain.__file__).parent / 'runner/toolchain-policy.json').read_text())
    monkeypatch.setattr(toolchain, 'run', lambda args, **kw: '')
    monkeypatch.setattr(toolchain, 'smoke', lambda *args, **kw: None)
    stage = toolchain.stage_release(tmp_path / 'releases', policy, package)
    assert json.loads((stage / 'package.json').read_text())['overrides']['tar']


def test_resolved_candidate_keeps_the_reviewed_security_overrides():
    package = Path(toolchain.__file__).parent / 'runner/toolchain'
    reviewed = json.loads((package / 'package.json').read_text())['overrides']
    got = toolchain.package_manifest({'deepsec': '2.3.17', 'codex': '0.163.0'},
                                     toolchain.reviewed_overrides(package))
    assert got['overrides']['tar'] == reviewed['tar']
    assert got['overrides']['@openai/codex'] == '0.163.0'


@pytest.mark.parametrize('override', [{'tar': 'latest'}, {'tar': '^8.0.5'},
                                      {'tar': 'npm:other@8.0.5'}, {'pkg': {'undici': ''}}, {'pkg': {}}])
def test_reviewed_override_must_be_an_exact_pin(tmp_path, override):
    package = tmp_path / 'reviewed'; package.mkdir()
    (package / 'package.json').write_text(json.dumps({'overrides': override}))
    with pytest.raises(RuntimeError, match='unpinned'):
        toolchain.reviewed_overrides(package)


def test_reviewer_probe_carries_the_reviewer_agents_own_tool_set():
    """The codex reviewer offers its local shell on every turn; the probe must too."""
    request = toolchain.reviewer_request(POLICY)
    assert request['tools'] == [{'type': 'local_shell'}]
    assert request['tool_choice'] == 'auto'


def test_readiness_fails_closed_when_the_provider_refuses_the_reviewers_tool_set(tmp_path, monkeypatch):
    """A provider that refuses local_shell refuses every review turn, so readiness must refuse too."""
    from model_gateway import client
    from model_gateway.client import GatewayError
    _installed(tmp_path)
    monkeypatch.setattr(toolchain, 'run', lambda args, **kw: 'codex-cli 0.162.1')

    def answer(operation, payload, **kw):
        if operation != 'native':
            return {'text': 'RADON_TOOLCHAIN_OK'}
        if payload['request'].get('tools'):
            raise GatewayError('exhausted', 'Available model providers were exhausted', 503,
                               attempted=('codex:http_400',))
        return {'status': 200, 'body': REVIEWER_STREAM, 'content_type': 'text/event-stream'}

    monkeypatch.setattr(client, 'request', answer)
    with pytest.raises(RuntimeError):
        toolchain.smoke(tmp_path, POLICY, inference=True)
