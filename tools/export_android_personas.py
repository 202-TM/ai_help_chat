"""Keep Android's bundled persona whitelist consistent with the shared PC catalog."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.personas import PERSONAS

if __name__ == '__main__':
    rows = [dict(id=p.id, label=p.label, instruction=p.instruction) for p in PERSONAS]
    assets = ROOT / 'mobile/android/app/src/main/assets'
    assets.mkdir(parents=True, exist_ok=True)
    (assets / 'personas.json').write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding='utf-8')
    (assets / 'personas.js').write_text(
        '/* Generated from core/personas.py; bundled, fixed persona catalog. */\nwindow.CHAT_PERSONAS = '
        + json.dumps(rows, ensure_ascii=False) + ';\n', encoding='utf-8')

    from core.providers import DRAFT_PROVIDERS
    providers = [dict(id=key, label=p.name, api=p.api_type, base=p.base, model=p.default) for key, p in DRAFT_PROVIDERS.items()]
    (assets / 'providers.json').write_text(json.dumps(providers, ensure_ascii=False, indent=2), encoding='utf-8')
    (assets / 'providers.js').write_text('/* Generated from core/providers.py. */\nwindow.CHAT_PROVIDERS = ' + json.dumps(providers, ensure_ascii=False) + ';\n', encoding='utf-8')
