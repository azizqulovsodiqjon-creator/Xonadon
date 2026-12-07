import hashlib
import io
import json
import os
from datetime import timedelta
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from PIL import Image

from . import ai, importer
from .models import ImportedPost, ImportSource, Listing, ListingImage, SiteSetting


def _post_html(post_id, text, photos=2, when=None, channel='jizzax_uy'):
    when = (when or timezone.now() - timedelta(hours=2)).strftime('%Y-%m-%dT%H:%M:%S+00:00')
    wraps = ''.join(
        f'<a class="tgme_widget_message_photo_wrap x{n}" href="https://t.me/{channel}/{post_id}" '
        f"style=\"width:400px;background-image:url('https://cdn4.telesco.pe/file/photo{post_id}_{n}.jpg')\"></a>"
        for n in range(photos))
    return (f'<div class="tgme_widget_message_wrap js-widget_message_wrap"><div class="tgme_widget_message" '
            f'data-post="{channel}/{post_id}">{wraps}'
            f'<div class="tgme_widget_message_text js-message_text" dir="auto">{text}</div>'
            f'<a class="tgme_widget_message_date" href="https://t.me/{channel}/{post_id}">'
            f'<time datetime="{when}" class="time">10:00</time></a></div></div>')


def _page(*posts, title='Jizzax uy bozori'):
    return (f'<html><head><meta property="og:title" content="{title}"></head><body>'
            f'<div class="tgme_channel_info"></div>{"".join(posts)}</body></html>')


FLAT_TEXT = ('Квартира сотилади ❗️<br>📐 96 м²<br>🚪 4 хона<br>🏬 4-қават<br>💰 Нархи 29 000$ келишилади<br>'
             '☎️ +998 90 123-45-67<br>#Олмазор сити, 37-уй<br>🏠| <a href="https://t.me/jizzax_uy">@JIZZAX_UY</a>')
FLAT_AI = {
    'is_listing': True, 'deal': 'sotuv', 'type_key': 'kvartira', 'price': 29000, 'currency': 'ye', 'rooms': 4,
    'area': 96, 'land_sotix': None, 'floor': '4', 'district': 'Jizzax shahri', 'address': 'Олмазор сити, 37-уй',
    'map_query': 'Olmazor City', 'repair': '', 'new_building': False, 'mortgage': False, 'owner': False,
    'title': 'Olmazor Cityda 4 xonali kvartira sotiladi',
    'desc': "Olmazor City hududida 4 xonali kvartira sotiladi. Maydoni 96 m², 4-qavatda joylashgan. Narxi kelishiladi.",
}


def _jpeg(seed='', size=(400, 300)):
    """A picture whose bytes differ from one `seed` to another, as two real photos do."""
    buf = io.BytesIO()
    Image.new('RGB', size, tuple(hashlib.md5(seed.encode('utf-8')).digest()[:3])).save(buf, 'JPEG')
    return buf.getvalue()


class ParserTests(TestCase):
    def test_posts_text_photos_and_date_are_read(self):
        page = _page(_post_html(11, FLAT_TEXT, photos=3), _post_html(12, 'Salom', photos=0))
        parsed = importer.parse_channel(page)
        self.assertEqual(parsed['title'], 'Jizzax uy bozori')
        first, second = parsed['posts']
        self.assertEqual((first['id'], first['url']), (11, 'https://t.me/jizzax_uy/11'))
        self.assertEqual(len(first['photos']), 3)
        self.assertIn('29 000$', first['text'])
        self.assertIn('\n', first['text'])          # <br> became a line break
        self.assertNotIn('<', first['text'])
        self.assertIsNotNone(first['posted_at'])
        self.assertEqual(second['photos'], [])

    def test_channel_names(self):
        self.assertEqual(importer.clean_handle('@Jizzax_Uy'), 'Jizzax_Uy')
        self.assertEqual(importer.clean_handle('https://t.me/s/jizzax_uy/55?x=1'), 'jizzax_uy')
        self.assertEqual(importer.clean_handle('t.me/jizzax_uy'), 'jizzax_uy')
        self.assertEqual(importer.clean_handle('https://evil.example/x'), '')
        self.assertEqual(importer.clean_handle('ab'), '')

    def test_phones_and_housing_filter(self):
        self.assertEqual(importer.phones_in('тел 97 725-87-76, +998 (90) 123 45 67'), ['977258776', '901234567'])
        self.assertEqual(importer.phones_in('нархи 2 500 000 сум, 96 м²'), [])
        self.assertTrue(importer.worth_asking('Ижара бор 2хона Олмазор ситида нархи 2млн'))
        self.assertFalse(importer.worth_asking('Iphone 13 pro max holati ideal, narxi 500$'))
        self.assertFalse(importer.worth_asking('DIYDOR CHOYXONASI xizmatingizda! Konsertga chiptalar sotiladi'))
        self.assertTrue(importer.worth_asking("Markazda do'kon sotiladi, 60 kvadrat"))
        self.assertTrue(importer.worth_asking('Zomin tumanida 6 sotix yer sotiladi'))

    def test_only_telegram_photo_servers_are_allowed(self):
        self.assertTrue(importer._allowed_photo('https://cdn4.telesco.pe/file/a.jpg'))
        self.assertFalse(importer._allowed_photo('http://cdn4.telesco.pe/file/a.jpg'))
        self.assertFalse(importer._allowed_photo('https://telesco.pe.evil.example/a.jpg'))
        self.assertFalse(importer._allowed_photo('https://169.254.169.254/latest'))


class NormalizeTests(TestCase):
    def test_complete_post_has_no_reasons(self):
        f, reasons = importer.normalize(dict(FLAT_AI), importer._to_text(FLAT_TEXT))
        self.assertEqual(reasons, [])
        self.assertEqual((f['deal'], f['type_key'], f['price'], f['currency']), ('sotuv', 'kvartira', 29000, 'ye'))
        self.assertEqual((f['rooms'], f['area'], f['floor'], f['phone']), (4, 96, '4', '901234567'))
        self.assertEqual(f['title'], FLAT_AI['title'])

    def test_missing_price_phone_and_district_are_named(self):
        raw = dict(FLAT_AI, price=None, district='Toshkent')
        f, reasons = importer.normalize(raw, 'Квартира сотилади 4 хона 96 м² 4-қават Олмазор сити')
        self.assertEqual(len(reasons), 3)
        self.assertEqual(f['phone'], '')
        self.assertEqual(f['district'], '')

    def test_invented_numbers_and_contacts_never_reach_the_listing(self):
        raw = dict(FLAT_AI, desc="Ajoyib kvartira, maydoni 150 m², 7 ta xona. Tel: +998 90 123 45 67, @makler, https://t.me/x",
                   title='7 xonali kvartira')
        f, _ = importer.normalize(raw, importer._to_text(FLAT_TEXT))
        self.assertNotIn('150', f['desc'])
        self.assertNotIn('7 xona', f['title'] + f['desc'])
        self.assertNotIn('@', f['desc'])
        self.assertIn('96', f['desc'])               # rebuilt from the checked fields instead

    def test_rent_in_thousands_without_a_currency_is_not_taken_for_dollars(self):
        text = 'Mekrayon 3 xona 4 etaj ijaraga beriladi 2 400  995501511'
        raw = dict(FLAT_AI, deal='ijara', price=2400, currency='ye', title='Mekrayon 3 xonali kvartira ijaraga beriladi',
                   address='Mekrayon', map_query='Mikrorayon', desc='Mikrorayonda 3 xonali kvartira ijaraga beriladi.')
        f, reasons = importer.normalize(raw, text)
        self.assertTrue(any('valyutasi' in r for r in reasons))
        _, reasons = importer.normalize(raw, text.replace('2 400', '2 400$'))
        self.assertEqual(reasons, [])
        _, reasons = importer.normalize(dict(raw, price=400), text.replace('2 400', '400'))
        self.assertEqual(reasons, [])                               # a few hundred can only be dollars

    def test_rough_title_is_rebuilt_from_the_fields(self):
        raw = dict(FLAT_AI, title='Olmazor City 4 xonali 4 etajli dom sotiladi')
        f, _ = importer.normalize(raw, importer._to_text(FLAT_TEXT))
        self.assertEqual(f['title'], 'Olmazor City: 4 xonali kvartira sotiladi')
        f, _ = importer.normalize(dict(FLAT_AI, title='Olmazor Cityda 4 xonali kvartira'), importer._to_text(FLAT_TEXT))
        self.assertTrue(f['title'].endswith('sotiladi'))

    def test_street_slang_does_not_reach_the_description(self):
        raw = dict(FLAT_AI, desc="Olmazor City hududida 4 xonali kvartira sotiladi. Kvartira 4-etajda joylashgan. Ataplana yug.")
        f, _ = importer.normalize(raw, importer._to_text(FLAT_TEXT))
        self.assertNotIn('etaj', f['desc'])
        self.assertNotIn('yug', f['desc'])
        self.assertIn('4 xonali kvartira', f['desc'])

    def test_unreal_price_is_flagged(self):
        _, reasons = importer.normalize(dict(FLAT_AI, price=29), importer._to_text(FLAT_TEXT))
        self.assertTrue(any('Narx' in r for r in reasons))


class RunTestBase(TestCase):
    def setUp(self):
        cache.clear()
        env = mock.patch.dict(os.environ, {'OPENAI_API_KEY': 'sk-test'})
        env.start()
        self.addCleanup(env.stop)
        self.source = ImportSource.objects.create(handle='jizzax_uy', title='Jizzax uy bozori')
        self.fetched = []
        self.pages = {'https://t.me/s/jizzax_uy': _page(_post_html(11, FLAT_TEXT))}
        self.map_hit = [{'lat': '40.1234', 'lon': '67.8321', 'place_rank': 22}]
        self.photo_bytes = _jpeg
        # the model that looks at pictures is a network call of its own; by default it says "a property"
        look = mock.patch.object(importer, 'photo_shows_property', return_value=True)
        self.look = look.start()
        self.addCleanup(look.stop)
        for target, value in ((importer, 'http_get'), (importer.time, 'sleep')):
            patcher = mock.patch.object(target, value, side_effect=self._http if value == 'http_get' else None)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _http(self, url, timeout=25, limit=0):
        self.fetched.append(url)
        if url in self.pages:
            return self.pages[url].encode('utf-8')
        if 'nominatim' in url:
            if 'q=Jizzax&' in url:               # the search for the town itself, not for a place inside it
                return json.dumps([{'lat': '40.1332', 'lon': '67.8234', 'place_rank': 16}]).encode('utf-8')
            return json.dumps(self.map_hit).encode('utf-8')
        if 'telesco.pe' in url:
            return self.photo_bytes(url)
        raise OSError('unexpected url ' + url)

    def _run(self, answer=FLAT_AI, **kw):
        with mock.patch.object(ai, 'chat', return_value=json.dumps(answer)) as chat:
            summary = importer.run(**kw)
        self.chat = chat
        return summary


class RunTests(RunTestBase):
    def test_complete_post_is_published_by_itself(self):
        summary = self._run()
        self.assertEqual((summary['published'], summary['review']), (1, 0))
        listing = Listing.objects.get()
        self.assertEqual(listing.title, FLAT_AI['title'])
        self.assertEqual((listing.price, listing.currency, listing.deal, listing.type_key), ('29000', 'ye', 'sotuv', 'kvartira'))
        self.assertEqual((listing.rooms, listing.area, listing.district), (4, 96, 'Jizzax shahri'))
        self.assertEqual(listing.phone, '+998901234567')
        self.assertEqual(listing.seller, settings.SUPPORT_USERNAME)
        self.assertAlmostEqual(listing.lat, 40.1234)
        self.assertIn('Manba: Telegram, «Jizzax uy bozori» kanali.', listing.desc)
        self.assertNotIn('@', listing.desc)
        self.assertNotIn('http', listing.desc)
        self.assertEqual(ListingImage.objects.filter(listing=listing).count(), 2)
        item = ImportedPost.objects.get()
        self.assertEqual((item.status, item.listing_id, item.external_id), ('published', listing.id, '11'))
        self.assertEqual(ai.rule_checks(listing), [])       # the site's own checker finds nothing to flag

    def test_same_post_is_not_taken_twice(self):
        self._run()
        summary = self._run()
        self.assertEqual(summary['new'], 0)
        self.chat.assert_not_called()
        self.assertEqual(Listing.objects.count(), 1)

    def test_same_ad_from_another_post_is_a_duplicate(self):
        self._run()
        self.pages['https://t.me/s/jizzax_uy'] = _page(_post_html(11, FLAT_TEXT), _post_html(12, FLAT_TEXT))
        summary = self._run()
        self.assertEqual(summary['duplicate'], 1)
        self.assertEqual(Listing.objects.count(), 1)
        self.assertEqual(ListingImage.objects.count(), 2)   # its photos were not even downloaded

    def test_ad_its_owner_already_posted_on_the_site_is_a_duplicate(self):
        Listing.objects.create(title='Kvartira', price='29 000', currency='ye', district='Jizzax shahri', lat=40.1, lng=67.8,
                               type='Kvartira', type_key='kvartira', seller='egasi', phone='+998 90 123 45 67', deal='sotuv')
        self.assertEqual(self._run()['duplicate'], 1)
        self.assertEqual(Listing.objects.count(), 1)

    def test_post_without_price_waits_for_the_admin(self):
        summary = self._run(dict(FLAT_AI, price=None, currency=None))
        self.assertEqual((summary['published'], summary['review']), (0, 1))
        self.assertEqual(Listing.objects.count(), 0)
        item = ImportedPost.objects.get()
        self.assertEqual(item.status, 'review')
        self.assertTrue(any('Narx' in r for r in item.reasons))
        self.assertEqual(len(item.data['image_ids']), 2)

    def test_named_place_the_map_does_not_know_is_published_with_a_note(self):
        self.map_hit = [{'lat': '40.12', 'lon': '67.83', 'place_rank': 16}]     # only the town itself was found
        self.assertEqual(self._run()['published'], 1)
        self.assertFalse(ImportedPost.objects.get().data['precise'])
        listing = Listing.objects.get()
        self.assertIn('Manzil: Olmazor City.', listing.desc)
        self.assertIn('taxminiy', listing.desc)
        self.assertLess(abs(listing.lat - 40.1332), 0.01)          # the pin stands at the centre of the town

    def test_place_not_found_waits_for_the_admin_when_the_switch_is_off(self):
        SiteSetting.put('import_loose_map', '0')
        self.map_hit = [{'lat': '40.12', 'lon': '67.83', 'place_rank': 16}]
        self.assertEqual(self._run()['review'], 1)
        self.assertTrue(any('xarita' in r for r in ImportedPost.objects.get().reasons))

    def test_post_that_names_no_place_waits_for_the_admin(self):
        self.map_hit = []
        self.assertEqual(self._run(dict(FLAT_AI, address='', map_query=''))['review'], 1)

    def test_same_name_in_a_far_away_place_is_not_trusted(self):
        self.map_hit = [{'lat': '40.9682', 'lon': '68.8559', 'place_rank': 19}]   # a village of that name, 120 km off
        self._run()
        self.assertFalse(ImportedPost.objects.get().data['precise'])
        self.assertLess(abs(Listing.objects.get().lat - 40.1332), 0.01)

    def test_property_outside_the_region_is_skipped(self):
        text = FLAT_TEXT.replace('#Олмазор сити, 37-уй', 'Тошкент, Олмазор тумани')
        self.pages['https://t.me/s/jizzax_uy'] = _page(_post_html(11, text))
        summary = self._run(dict(FLAT_AI, in_region=False))
        self.assertEqual((summary['skipped'], Listing.objects.count()), (1, 0))
        self.assertIn('tashqarida', ImportedPost.objects.get().reasons[0])

    def test_ai_guess_alone_does_not_put_a_post_outside_the_region(self):
        self.assertEqual(self._run(dict(FLAT_AI, in_region=False))['published'], 1)

    def test_video_post_uses_the_still_frame_as_its_photo(self):
        video = ('<a class="tgme_widget_message_video_player" href="https://t.me/jizzax_uy/11">'
                 "<i class=\"tgme_widget_message_video_thumb\" style=\"background-image:url('https://cdn4.telesco.pe/file/v11.jpg')\"></i></a>")
        page = _page(_post_html(11, FLAT_TEXT, photos=0)).replace('<div class="tgme_widget_message_text', video + '<div class="tgme_widget_message_text')
        self.pages['https://t.me/s/jizzax_uy'] = page
        self.assertEqual(self._run()['published'], 1)
        self.assertEqual(ListingImage.objects.filter(listing=Listing.objects.get()).count(), 1)

    def test_older_pages_are_read_until_posts_get_too_old(self):
        more = '<a class="tme_messages_more js-messages_more" data-before="{}" href="#"></a>'
        day = timedelta(days=1)
        now = timezone.now()
        self.pages = {
            'https://t.me/s/jizzax_uy': _page(more.format(30), _post_html(30, FLAT_TEXT, when=now - day)),
            'https://t.me/s/jizzax_uy?before=30': _page(
                more.format(20), _post_html(20, FLAT_TEXT.replace('123-45-67', '123-45-11'), when=now - 3 * day)),
            'https://t.me/s/jizzax_uy?before=20': _page(
                more.format(10), _post_html(10, FLAT_TEXT.replace('123-45-67', '123-45-22'), when=now - 30 * day)),
            'https://t.me/s/jizzax_uy?before=10': _page(_post_html(5, FLAT_TEXT, when=now - 40 * day)),
        }
        summary = self._run()
        self.assertEqual(summary['published'], 2)                   # the 30-day-old post is not taken
        self.assertNotIn('https://t.me/s/jizzax_uy?before=10', self.fetched)

    def test_post_without_photo_waits_for_the_admin(self):
        self.pages['https://t.me/s/jizzax_uy'] = _page(_post_html(11, FLAT_TEXT, photos=0))
        self.assertEqual(self._run()['review'], 1)

    def test_not_housing_and_old_posts_cost_no_ai_call(self):
        old = timezone.now() - timedelta(days=30)
        self.pages['https://t.me/s/jizzax_uy'] = _page(_post_html(5, FLAT_TEXT, when=old), _post_html(6, 'Iphone 13 holati ideal 500$'))
        summary = self._run()
        self.chat.assert_not_called()
        self.assertEqual((summary['new'], summary['skipped']), (1, 1))
        self.assertFalse(ImportedPost.objects.filter(external_id='5').exists())

    def test_wanted_ads_are_skipped(self):
        self.assertEqual(self._run(dict(FLAT_AI, is_listing=False))['skipped'], 1)
        self.assertEqual(Listing.objects.count(), 0)

    def test_ai_allowance_per_run_is_kept(self):
        self.pages['https://t.me/s/jizzax_uy'] = _page(*[
            _post_html(20 + n, FLAT_TEXT.replace('123-45-67', f'123-45-6{n}')) for n in range(3)])
        self._run(max_ai=2)
        self.assertEqual(self.chat.call_count, 2)
        self.assertEqual(ImportedPost.objects.count(), 2)          # the third stays for the next run

    def test_ai_failure_loses_nothing(self):
        with mock.patch.object(ai, 'chat', side_effect=ai.AIError('limit')):
            summary = importer.run()
        self.assertTrue(summary['errors'])
        self.assertEqual(ImportedPost.objects.count(), 0)
        self.assertEqual(self._run()['published'], 1)              # and the lock was released

    def test_post_that_names_no_town_takes_the_place_in_the_channel_name(self):
        self.assertEqual(self._run(dict(FLAT_AI, district=None))['published'], 1)
        self.assertEqual(Listing.objects.get().district, 'Jizzax shahri')
        dostlik = ImportSource(handle='dostlik_elonlari', title="DOʻSTLIK EʼLONLARI | Rasmiy Kanal")
        self.assertEqual(importer.channel_district(dostlik), "Do'stlik tumani")

    def test_post_that_names_no_town_in_a_channel_without_a_place_waits(self):
        ImportSource.objects.filter(pk=self.source.pk).update(handle='uy_bozor', title='Uy bozor')
        self.pages = {'https://t.me/s/uy_bozor': _page(_post_html(11, FLAT_TEXT, channel='uy_bozor'), title='Uy bozor')}
        self.assertEqual(self._run(dict(FLAT_AI, district=None))['review'], 1)

    def test_price_the_post_does_not_show_waits_for_the_admin(self):
        self.assertEqual(self._run(dict(FLAT_AI, price=31000))['review'], 1)
        self.assertTrue(any('mos kelmadi' in r for r in ImportedPost.objects.get().reasons))
        self.assertTrue(importer.price_stands_in(2500000, 'ijara 2 mln 500 ming, tel 90 123 45 67'))
        self.assertTrue(importer.price_stands_in(1800000, "narxi 1.800 million so'm"))
        self.assertFalse(importer.price_stands_in(901234, 'narxi kelishiladi, tel 90 123 45 67'))   # a phone is not a price

    def test_picture_that_is_not_the_property_waits_for_the_admin(self):
        self.look.return_value = False
        self.assertEqual(self._run()['review'], 1)
        item = ImportedPost.objects.get()
        self.assertEqual(item.data['photo_check'], 'not_property')
        self.assertTrue(any('rasm' in r.lower() for r in item.reasons))

    def test_ad_is_published_when_no_model_can_look_at_pictures(self):
        self.look.return_value = None
        self.assertEqual(self._run()['published'], 1)
        self.assertEqual(ImportedPost.objects.get().data['photo_check'], 'unchecked')

    def test_pictures_are_looked_at_only_for_ads_that_passed_the_rest(self):
        self._run(dict(FLAT_AI, price=None))
        self.look.assert_not_called()

    def test_tiny_pictures_are_not_used(self):
        self.photo_bytes = lambda url: _jpeg(url, size=(120, 90))
        self.assertEqual(self._run()['review'], 1)
        self.assertEqual(ListingImage.objects.count(), 0)

    def test_pictures_seen_under_another_ad_are_not_used_again(self):
        self._run()
        other = FLAT_TEXT.replace('123-45-67', '765-43-21').replace('29 000', '35 000')
        self.pages['https://t.me/s/jizzax_uy'] = _page(_post_html(11, FLAT_TEXT), _post_html(12, other))
        self.photo_bytes = lambda url: _jpeg(url.replace('photo12_', 'photo11_'))     # the same two pictures again
        summary = self._run(dict(FLAT_AI, price=35000))
        self.assertEqual(summary['review'], 1)
        self.assertTrue(any('boshqa' in r for r in ImportedPost.objects.get(external_id='12').reasons))
        self.assertEqual(ListingImage.objects.count(), 2)

    def test_scam_wording_waits_for_the_admin(self):
        answer = dict(FLAT_AI, desc="Olmazor City hududida 4 xonali kvartira sotiladi. Oldindan to'lov kartaga o'tkaziladi.")
        self.assertEqual(self._run(answer)['review'], 1)
        self.assertTrue(any('firibgarlik' in r for r in ImportedPost.objects.get().reasons))

    def test_minute_limit_of_the_ai_is_waited_out(self):
        # the service's real wording: "today" in it must not be taken for a used-up daily allowance
        limit = ai.AIError('groq HTTP 429: Rate limit reached on tokens per minute (TPM): Limit 8000, Used 6692. '
                           'Please try again in 4.2s. Need more tokens? Upgrade to Dev Tier today')
        limit.status = 429
        with mock.patch.object(ai, 'chat', side_effect=[limit, json.dumps(FLAT_AI)]):
            self.assertEqual(importer.run()['published'], 1)

    def test_daily_limit_of_the_ai_ends_the_run(self):
        limit = ai.AIError('groq HTTP 429: Rate limit reached on tokens per day (TPD): Limit 200000')
        limit.status = 429
        with mock.patch.object(ai, 'chat', side_effect=[limit, json.dumps(FLAT_AI)]) as chat:
            summary = importer.run()
        self.assertEqual((chat.call_count, summary['published']), (1, 0))
        self.assertEqual(ImportedPost.objects.count(), 0)          # the post stays for the next run

    def test_questions_to_the_ai_are_spread_out(self):
        self.pages['https://t.me/s/jizzax_uy'] = _page(*[
            _post_html(20 + n, FLAT_TEXT.replace('123-45-67', f'123-45-6{n}')) for n in range(3)])
        with mock.patch.object(importer.time, 'sleep') as sleep:
            self._run(max_publish=5)
        self.assertEqual(len([c for c in sleep.call_args_list if c.args and c.args[0] > 10]), 2)

    def _three_ads(self):
        hour = timedelta(hours=1)
        now = timezone.now()
        self.pages['https://t.me/s/jizzax_uy'] = _page(*[
            _post_html(20 + n, FLAT_TEXT.replace('123-45-67', f'123-45-6{n}'), when=now - (5 - n) * hour) for n in range(3)])

    def test_a_run_publishes_two_ads_newest_first_and_leaves_the_rest(self):
        self._three_ads()
        self.assertEqual(self._run()['published'], 2)
        self.assertEqual(self.chat.call_count, 2)                   # the third was not even read by the AI
        self.assertEqual(set(ImportedPost.objects.values_list('external_id', flat=True)), {'21', '22'})
        self.assertEqual(self._run()['published'], 1)               # the next run takes the one that was left
        self.assertEqual(Listing.objects.count(), 3)

    def test_ad_waiting_for_the_admin_does_not_use_up_the_share(self):
        self._three_ads()
        answers = [json.dumps(dict(FLAT_AI, price=None)), json.dumps(FLAT_AI), json.dumps(FLAT_AI)]
        with mock.patch.object(ai, 'chat', side_effect=answers):
            summary = importer.run()
        self.assertEqual((summary['review'], summary['published']), (1, 2))

    def test_complete_ads_go_out_as_top_and_every_third_as_vip(self):
        self._three_ads()
        self._run(max_publish=3)
        tiers = [(x.top, x.vip, x.posted_tier) for x in Listing.objects.order_by('id')]
        self.assertEqual(tiers, [(True, False, 'top'), (True, False, 'top'), (False, True, 'vip')])

    def test_dry_run_saves_nothing(self):
        summary = self._run(dry_run=True)
        self.assertEqual(summary['published'], 1)
        self.assertEqual((Listing.objects.count(), ImportedPost.objects.count(), ListingImage.objects.count()), (0, 0, 0))

    def test_two_runs_cannot_overlap(self):
        self.assertTrue(importer._take_lock())
        self.assertFalse(self._run()['ok'])
        importer._release_lock()
        self.assertTrue(self._run()['ok'])

    def test_auto_published_listing_is_removed_after_its_days(self):
        self._run()
        ImportedPost.objects.update(published_at=timezone.now() - timedelta(days=importer.keep_days() + 1))
        self.assertEqual(importer.expire_old(), 1)
        self.assertEqual(Listing.objects.count(), 0)
        self.assertEqual(ImportedPost.objects.get().status, 'expired')

    def test_without_ai_nothing_runs(self):
        with mock.patch.dict(os.environ, {'OPENAI_API_KEY': ''}):
            summary = importer.run()
        self.assertFalse(summary['ok'])
        self.assertEqual(self.fetched, [])


class PhotoLookTests(TestCase):
    PICTURE = 'data:image/jpeg;base64,AAAA'

    def setUp(self):
        cache.clear()
        env = mock.patch.dict(os.environ, {'AI_API_KEY': 'gsk_test', 'AI_PROVIDER': 'groq'})
        env.start()
        self.addCleanup(env.stop)

    def _answer(self, text):
        return {'choices': [{'message': {'content': text}}]}

    def test_the_picture_goes_to_a_model_that_can_see(self):
        with mock.patch.object(ai, 'post_json', return_value=self._answer('{"property": true}')) as post:
            self.assertIs(importer.photo_shows_property(self.PICTURE), True)
        payload = post.call_args.args[1]
        self.assertEqual(payload['model'], importer.VISION_MODELS['groq'])
        self.assertEqual(payload['messages'][0]['content'][1]['image_url']['url'], self.PICTURE)
        with mock.patch.object(ai, 'post_json', return_value=self._answer('```json\n{"property": false}\n```')):
            self.assertIs(importer.photo_shows_property(self.PICTURE), False)

    def test_a_missing_model_is_not_asked_again_for_a_while(self):
        gone = ai.AIError('groq HTTP 404: model not found')
        gone.status = 404
        with mock.patch.object(ai, 'post_json', side_effect=gone) as post:
            self.assertIsNone(importer.photo_shows_property(self.PICTURE))
            self.assertIsNone(importer.photo_shows_property(self.PICTURE))
        self.assertEqual(post.call_count, 1)

    def test_an_odd_answer_counts_as_not_checked(self):
        with mock.patch.object(ai, 'post_json', return_value=self._answer('I think it is a nice flat')):
            self.assertIsNone(importer.photo_shows_property(self.PICTURE))


class AdminApiTests(RunTestBase):
    def _admin(self):
        self.client.force_login(User.objects.create_superuser('boss', password='x'))

    def _json(self, path, body):
        return self.client.post(path, json.dumps(body), content_type='application/json')

    def test_everything_is_admin_only(self):
        self.assertIn(self.client.get('/api/admin/imports/').status_code, (401, 403))
        for path in ('source/', 'run/', '1/decide/'):
            self.assertIn(self._json('/api/admin/imports/' + path, {}).status_code, (401, 403))
        self.client.force_login(User.objects.create_user('odam', password='x'))
        self.assertEqual(self.client.get('/api/admin/imports/').status_code, 403)

    def test_admin_sees_sources_and_the_queue(self):
        self._run(dict(FLAT_AI, price=None))
        self._admin()
        d = self.client.get('/api/admin/imports/').json()
        self.assertEqual(d['sources'][0]['handle'], 'jizzax_uy')
        self.assertEqual(d['sources'][0]['review'], 1)
        self.assertEqual(len(d['queue']), 1)
        self.assertTrue(d['queue'][0]['photo'].startswith('data:image/'))
        self.assertEqual(d['queue'][0]['fields']['phone'], '901234567')

    def test_admin_fills_the_gap_and_publishes(self):
        self._run(dict(FLAT_AI, price=None))
        item = ImportedPost.objects.get()
        self._admin()
        r = self._json(f'/api/admin/imports/{item.id}/decide/', {'decision': 'publish', 'fields': {'title': 'ab'}})
        self.assertEqual(r.status_code, 400)                       # still no price, and the title is too short
        r = self._json(f'/api/admin/imports/{item.id}/decide/', {'decision': 'publish', 'fields': {'price': '31 000', 'currency': 'ye'}})
        self.assertTrue(r.json()['ok'])
        listing = Listing.objects.get()
        self.assertEqual(listing.price, '31000')
        self.assertEqual((listing.top, listing.vip), (False, False))     # ordinary unless the admin picks a tier
        self.assertEqual(ListingImage.objects.filter(listing=listing).count(), 2)
        item.refresh_from_db()
        self.assertEqual((item.status, item.listing_id), ('published', listing.id))
        self.assertEqual(self._json(f'/api/admin/imports/{item.id}/decide/', {'decision': 'publish'}).status_code, 404)

    def test_admin_picks_the_tier_of_an_ad_that_waited(self):
        self._run(dict(FLAT_AI, price=None))
        item = ImportedPost.objects.get()
        self._admin()
        r = self._json(f'/api/admin/imports/{item.id}/decide/',
                       {'decision': 'publish', 'fields': {'price': '31 000', 'currency': 'ye', 'tier': 'vip'}})
        self.assertTrue(r.json()['ok'])
        listing = Listing.objects.get()
        self.assertEqual((listing.top, listing.vip, listing.posted_tier), (False, True, 'vip'))

    def test_admin_rejects_and_the_photos_go(self):
        self._run(dict(FLAT_AI, price=None))
        item = ImportedPost.objects.get()
        self._admin()
        self.assertTrue(self._json(f'/api/admin/imports/{item.id}/decide/', {'decision': 'reject'}).json()['ok'])
        self.assertEqual(ListingImage.objects.count(), 0)
        self.assertEqual(ImportedPost.objects.get().status, 'rejected')
        self._run()                                                # a rejected post never comes back
        self.assertEqual(Listing.objects.count(), 0)

    def test_admin_adds_switches_off_and_removes_a_channel(self):
        self._admin()
        self.pages['https://t.me/s/jizzax_ijara'] = _page(_post_html(3, 'Ижара бор', channel='jizzax_ijara'), title='JIZZAX IJARA')
        r = self._json('/api/admin/imports/source/', {'handle': 'https://t.me/jizzax_ijara'})
        self.assertEqual(r.json()['title'], 'JIZZAX IJARA')
        self.assertEqual(self._json('/api/admin/imports/source/', {'handle': '@jizzax_ijara'}).status_code, 400)   # twice
        self.assertEqual(self._json('/api/admin/imports/source/', {'handle': 'http://evil.example/a'}).status_code, 400)
        self.assertEqual(self._json('/api/admin/imports/source/', {'handle': 'yopiq_kanal'}).status_code, 400)     # cannot be read
        source = ImportSource.objects.get(handle='jizzax_ijara')
        self._json('/api/admin/imports/source/', {'id': source.id, 'active': False})
        self.assertFalse(ImportSource.objects.get(pk=source.id).active)
        self._json('/api/admin/imports/source/', {'id': source.id, 'delete': True})
        self.assertFalse(ImportSource.objects.filter(pk=source.id).exists())

    def test_run_button_and_auto_switch(self):
        self._admin()
        with mock.patch.object(importer, 'run_in_background') as start:
            self.assertTrue(self._json('/api/admin/imports/run/', {}).json()['ok'])
        start.assert_called_once()
        self._json('/api/admin/imports/run/', {'auto': False})
        self.assertFalse(self.client.get('/api/admin/imports/').json()['auto'])
