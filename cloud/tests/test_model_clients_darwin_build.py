"""Cross-build a minimal Darwin-only bundle from locked native optional packages."""
from pathlib import Path
import json
import shutil
import subprocess
import pytest

ROOT=Path(__file__).resolve().parents[2]
BUILDER=ROOT/'docker/app/vendor-clis/install-darwin.cjs'
MACHO=b'\xcf\xfa\xed\xfe\x0c\x00\x00\x01'+b'fixture'


def source(tmp_path):
    root=tmp_path/'source';root.mkdir()
    package={'dependencies':{'@anthropic-ai/claude-code':'2.1.311','@openai/codex':'0.160.1','@xai-official/grok':'1.0.70'}}
    (root/'package.json').write_text(json.dumps(package))
    entries={}
    for name,version,binary in [('@anthropic-ai/claude-code-darwin-arm64','2.1.311','claude'),('@openai/codex-darwin-arm64','0.160.1-darwin-arm64','vendor/aarch64-apple-darwin/bin/codex'),('@xai-official/grok-darwin-arm64','1.0.70','bin/grok.br')]:
        folder=root/'node_modules'/name;folder.mkdir(parents=True)
        (folder/'package.json').write_text(json.dumps({'version':version}))
        target=folder/binary;target.parent.mkdir(parents=True,exist_ok=True)
        target.write_bytes(MACHO)
        if name.startswith('@xai'):
            subprocess.run(['node','-e','const f=require("fs"),z=require("zlib");f.writeFileSync(process.argv[1],z.brotliCompressSync(f.readFileSync(process.argv[1])))',str(target)],check=True)
        entries['node_modules/'+name]={'version':version}
    rg=root/'node_modules/@openai/codex-darwin-arm64/vendor/aarch64-apple-darwin/codex-path/rg';rg.parent.mkdir(parents=True);rg.write_bytes(MACHO)
    # Codex 0.179 runs every tool through this sibling of bin/codex (2026-12-22).
    (root/'node_modules/@openai/codex-darwin-arm64/vendor/aarch64-apple-darwin/bin/codex-code-mode-host').write_bytes(MACHO)
    (root/'package-lock.json').write_text(json.dumps({'packages':entries}))
    helpers=tmp_path/'helpers';helpers.mkdir()
    for name in ('__init__.py','client.py','cli.py','cli_bridge.py'):(helpers/name).write_text('# public helper\n')
    return root,helpers


def build(root,helpers,out):
    assert BUILDER.is_file(), 'Darwin builder is required'
    return subprocess.run(['node','-e','require(process.argv[1]).materialize({sourceRoot:process.argv[2],helpersRoot:process.argv[3],targetRoot:process.argv[4]})',str(BUILDER),str(root),str(helpers),str(out)],capture_output=True,text=True)


@pytest.mark.skipif(not shutil.which('node'),reason='Node toolchain unavailable')
def test_cross_builder_exports_only_native_executables_and_public_helpers(tmp_path):
    root,helpers=source(tmp_path);out=tmp_path/'out'
    result=build(root,helpers,out)
    assert result.returncode==0,result.stderr
    files={str(path.relative_to(out)) for path in out.rglob('*') if path.is_file()}
    assert files=={'package.json',*(f'bin/{name}' for name in ('claude','codex','grok','rg','codex-code-mode-host')),*(f'model_gateway/{name}' for name in ('__init__.py','client.py','cli.py','cli_bridge.py'))}
    assert all((out/'bin'/name).read_bytes()==MACHO for name in ('claude','codex','grok','rg','codex-code-mode-host'))
    assert not any(path.is_symlink() for path in out.rglob('*'))


def test_cross_builder_refuses_wrong_architecture_before_export(tmp_path):
    root,helpers=source(tmp_path)
    (root/'node_modules/@anthropic-ai/claude-code-darwin-arm64/claude').write_bytes(b'\x7fELF-Linux')
    result=build(root,helpers,tmp_path/'out')
    assert result.returncode!=0


def test_cross_builder_refuses_package_pin_drift(tmp_path):
    root,helpers=source(tmp_path)
    (root/'node_modules/@anthropic-ai/claude-code-darwin-arm64/package.json').write_text('{"version":"latest"}')
    result=build(root,helpers,tmp_path/'out')
    assert result.returncode!=0


def test_darwin_payload_and_native_smoke_are_required_image_gates():
    docker=(ROOT/'docker/app/Dockerfile.python').read_text()
    workflow=(ROOT/'.github/workflows/app-images.yml').read_text()
    assert 'AS vendor-clis-darwin' in docker
    assert '--from=vendor-clis-darwin /opt/radon-darwin /opt/radon-darwin' in docker
    assert 'darwin-clients:' in workflow and 'runs-on: macos-15' in workflow
    assert 'codesign --verify --strict' in workflow
    assert 'check_model_cli_transport.py' in workflow
    assert 'npm ci --ignore-scripts' in workflow


def test_signature_gate_checks_every_binary_the_builder_exports():
    import importlib.util
    import re
    exported=set(re.findall(r"^\s+\['([^']+)',\s+'@", BUILDER.read_text(), re.M))
    assert exported
    workflow=(ROOT/'.github/workflows/app-images.yml').read_text()
    match=re.search(r'^ *for cli in ([^;\n]+); do', workflow, re.M)
    assert match, 'darwin signature gate has no cli loop'
    signed=set(match.group(1).split())
    spec=importlib.util.spec_from_file_location('mac_gateway', ROOT/'cloud/scripts/mac_model_gateway.py')
    mac=importlib.util.module_from_spec(spec); spec.loader.exec_module(mac)
    spec=importlib.util.spec_from_file_location('model_clients', ROOT/'cloud/scripts/model_clients.py')
    clients=importlib.util.module_from_spec(spec); spec.loader.exec_module(clients)
    assert signed==exported==set(mac.COMMANDS)==set(clients.DARWIN_COMMANDS)
    assert 'codex-code-mode-host' in signed


@pytest.mark.skipif(not shutil.which('node'),reason='Node toolchain unavailable')
def test_a_codex_package_without_its_code_mode_host_is_refused(tmp_path):
    root,helpers=source(tmp_path);out=tmp_path/'out'
    (root/'node_modules/@openai/codex-darwin-arm64/vendor/aarch64-apple-darwin/bin/codex-code-mode-host').unlink()
    result=build(root,helpers,out)
    assert result.returncode!=0
    assert not out.exists()
