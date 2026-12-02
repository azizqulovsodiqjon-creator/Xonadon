"""
python manage.py ai_check

Shows which AI services are connected (see listings/ai.py) and asks each one a
tiny test question. If the configured model does not answer, it tries the other
models the key can see and prints the one to put into .env.
Keys are never printed in full.
"""
from django.core.management.base import BaseCommand

from listings import ai

# Which model names to prefer when looking for a working one (first match wins).
PREFER = {
    'gemini': ['flash-lite', 'flash'],
    'groq': ['llama-3.3-70b', '70b', 'gpt-oss-120b', 'gpt-oss', 'llama'],
    'openrouter': [':free'],
    'openai': ['gpt-4o-mini', 'mini'],
}
SKIP = ('embed', 'whisper', 'tts', 'audio', 'image', 'vision-only', 'guard', 'live', 'imagen', 'veo', 'aqa')
QUESTION = [{'role': 'user', 'content': 'Reply with the single word: OK'}]


def model_ids(provider):
    data = ai.get_json('/models', provider=provider)
    ids = [str(m.get('id', '')).replace('models/', '') for m in (data.get('data') or []) if isinstance(m, dict)]
    return [i for i in ids if i and not any(x in i.lower() for x in SKIP)]


def candidates(provider, ids):
    out = []
    for word in PREFER.get(provider['name'], []):
        out += [i for i in ids if word in i.lower() and i not in out]
    return (out or ids)[:6]


class Command(BaseCommand):
    help = "AI xizmatlari ulanganini va javob berishini tekshiradi."

    def handle(self, *args, **options):
        found = ai.providers()
        if not found:
            self.stdout.write("AI ulanmagan: .env faylida AI_API_KEY yo'q.")
            return
        for n, provider in enumerate(found, 1):
            key = provider['key']
            self.stdout.write(f"\n{n}. {provider['name']}  ({provider['slot']}_API_KEY = ...{key[-4:]})")
            self.stdout.write(f"   manzil: {provider['base']}")
            self.stdout.write(f"   model:  {provider['model']}")
            try:
                answer = ai.ask(provider, QUESTION, max_tokens=20, temperature=0)
                self.stdout.write(self.style.SUCCESS(f"   ISHLAYAPTI - javob: {answer[:40]}"))
                continue
            except ai.AIError as exc:
                self.stdout.write(self.style.WARNING(f"   Javob bermadi: {str(exc)[:220]}"))
            try:
                ids = model_ids(provider)
            except ai.AIError as exc:
                self.stdout.write(self.style.ERROR(f"   Modellar ro'yxatini olib bo'lmadi (kalit xato bo'lishi mumkin): {str(exc)[:160]}"))
                continue
            self.stdout.write("   Kalit ko'radigan modellar: " + ', '.join(ids[:20]) + (' ...' if len(ids) > 20 else ''))
            for model in candidates(provider, ids):
                if model == provider['model']:
                    continue
                try:
                    ai.ask(dict(provider, model=model), QUESTION, max_tokens=20, temperature=0)
                except ai.AIError as exc:
                    self.stdout.write(f"   - {model}: yo'q ({exc.status or 'xato'})")
                    continue
                self.stdout.write(self.style.SUCCESS(
                    f"   Ishlaydigan model topildi. .env fayliga shu qatorni qo'shing:\n   {provider['slot']}_MODEL={model}"
                    if provider['slot'] != 'OPENAI' else
                    f"   Ishlaydigan model topildi. .env fayliga shu qatorni qo'shing:\n   OPENAI_TEXT_MODEL={model}"))
                break
            else:
                self.stdout.write(self.style.ERROR("   Hech bir model javob bermadi (kunlik limit tugagan yoki kalit ishlamaydi)."))
