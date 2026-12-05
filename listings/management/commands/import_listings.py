"""
python manage.py import_listings                     read every active channel once
python manage.py import_listings --add jizzax_uy     add a channel to the list (then read it)
python manage.py import_listings --dry-run           show what would happen, save nothing
python manage.py import_listings --source jizzax_uy  only this channel
python manage.py import_listings --limit 5           ask the AI about at most 5 posts

See listings/importer.py for how a post becomes a listing.
"""
from django.core.management.base import BaseCommand

from listings import importer
from listings.models import ImportSource


class Command(BaseCommand):
    help = "Telegram kanallardagi uy-joy e'lonlarini saytga olib kiradi."

    def add_arguments(self, parser):
        parser.add_argument('--add', action='append', default=[], help="Kanal qo'shish (@nom yoki t.me/nom)")
        parser.add_argument('--source', action='append', default=[], help='Faqat shu kanal')
        parser.add_argument('--dry-run', action='store_true', help="Hech narsa saqlamasdan ko'rsatish")
        parser.add_argument('--limit', type=int, default=None, help="AI ga eng ko'pi bilan nechta post berilsin")

    def handle(self, *args, **options):
        for raw in options['add']:
            handle = importer.clean_handle(raw)
            if not handle:
                self.stdout.write(f"{raw}: bu kanal nomi emas.")
                continue
            source, created = ImportSource.objects.get_or_create(handle=handle)
            self.stdout.write(f"{handle}: " + ("qo'shildi" if created else "allaqachon bor"))
        handles = [importer.clean_handle(h) for h in options['source']] or None
        summary = importer.run(handles=handles, dry_run=options['dry_run'], max_ai=options['limit'],
                               log=lambda line: self.stdout.write(line))
        self.stdout.write(
            f"\nO'qildi: {summary['seen']} post, yangi: {summary['new']}. Saytga chiqdi: {summary['published']}, "
            f"admin kutmoqda: {summary['review']}, takror: {summary['duplicate']}, e'lon emas: {summary['skipped']}, "
            f"muddati o'tib o'chirildi: {summary['expired']}.")
        for error in summary['errors']:
            self.stdout.write(f"Xato: {error}")
