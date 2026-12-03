"""
python manage.py ai_check

Shows which AI services are connected (see listings/ai.py) and asks each one a
tiny test question. If the configured model does not answer, it tries the other
models the key can see and says which one works (the site switches to it by
itself; the printed .env line just makes the choice permanent).
Keys are never printed in full.
"""
from django.core.management.base import BaseCommand

from listings import ai

QUESTION = [{'role': 'user', 'content': 'Reply with the single word: OK'}]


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
                answer = ai.ask(provider, QUESTION, max_tokens=200, temperature=0)
                self.stdout.write(self.style.SUCCESS(f"   ISHLAYAPTI - javob: {answer[:40]}"))
                continue
            except ai.AIError as exc:
                self.stdout.write(self.style.WARNING(f"   Javob bermadi: {str(exc)[:220]}"))
            try:
                ids = ai.model_ids(provider)
            except ai.AIError as exc:
                self.stdout.write(self.style.ERROR(f"   Modellar ro'yxatini olib bo'lmadi (kalit xato bo'lishi mumkin): {str(exc)[:160]}"))
                continue
            self.stdout.write("   Kalit ko'radigan modellar: " + ', '.join(ids[:20]) + (' ...' if len(ids) > 20 else ''))
            setting = 'OPENAI_TEXT_MODEL' if provider['slot'] == 'OPENAI' else f"{provider['slot']}_MODEL"
            for model in ids[:6]:
                if model == provider['model']:
                    continue
                try:
                    answer = ai.ask(dict(provider, model=model), QUESTION, max_tokens=200, temperature=0)
                except ai.AIError as exc:
                    self.stdout.write(f"   - {model}: yo'q ({str(exc)[:120]})")
                    continue
                self.stdout.write(self.style.SUCCESS(f"   ISHLAYAPTI - {model} javob berdi: {answer[:40]}"))
                self.stdout.write(f"   Sayt shu modelga o'zi o'tadi. Doimiy qilish uchun .env ga: {setting}={model}")
                break
            else:
                self.stdout.write(self.style.ERROR("   Hech bir model javob bermadi (kunlik limit tugagan yoki kalit ishlamaydi)."))
