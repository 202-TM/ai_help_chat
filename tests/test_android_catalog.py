import json
from pathlib import Path

from core.personas import PERSONAS


def test_android_personas_match_the_shared_pc_whitelist():
    assets = Path(__file__).resolve().parents[1] / 'mobile/android/app/src/main/assets'
    expected = [dict(id=p.id, label=p.label, instruction=p.instruction) for p in PERSONAS]
    assert json.loads((assets / 'personas.json').read_text(encoding='utf-8')) == expected
    script = (assets / 'personas.js').read_text(encoding='utf-8').split('window.CHAT_PERSONAS = ', 1)[1].rstrip(' ;\n')
    assert json.loads(script) == expected


def test_android_model_catalog_matches_pc():
    from core.providers import DRAFT_PROVIDERS
    assets=Path(__file__).resolve().parents[1]/'mobile/android/app/src/main/assets'
    expected=[dict(id=key,label=p.name,api=p.api_type,base=p.base,model=p.default) for key,p in DRAFT_PROVIDERS.items()]
    assert json.loads((assets/'providers.json').read_text(encoding='utf-8'))==expected
    script=(assets/'providers.js').read_text(encoding='utf-8').split('window.CHAT_PROVIDERS = ',1)[1].rstrip(' ;\n')
    assert json.loads(script)==expected
