import base64
import hashlib
import io
import os
from unittest import mock

from django.test import RequestFactory, TestCase, override_settings
from PIL import Image

from . import social, translate

# No real calls to the translation service from tests: a fake translator
# that just tags the text, run inline instead of in a background thread.
translate._call = lambda text, src, dst: f'[{dst}] {text}'
translate.translate_in_background = translate.translate_listing
from .models import CadastreCheck, Listing, ListingImage, Profile, SiteSetting, UzPayment, Visitor


def _photo_data_url(w, h):
    buf = io.BytesIO()
    Image.new('RGB', (w, h), (90, 120, 150)).save(buf, 'JPEG')
    return 'data:image/jpeg;base64,' + base64.b64encode(buf.getvalue()).decode()


def _make_listing(photos=2, **extra):
    listing = Listing.objects.create(
        title="3 xonali kvartira", price='52000', currency='ye', district='Jizzax shahri',
        lat=40.12, lng=67.84, type='Kvartira', type_key='kvartira', seller='ali', rooms=3, area=78,
        **extra)
    for _ in range(photos):
        ListingImage.objects.create(listing=listing, image=_photo_data_url(900, 1200))
    return listing


def _login_as(client, username, **fields):
    """Log the test client in as this site user (the server trusts only
    the login session, not a username sent in the request)."""
    profile = Profile.objects.filter(username=username).first() or Profile.objects.create(username=username, **fields)
    session = client.session
    session['profile_id'] = profile.id
    session.save()
    return profile


def _run_inline(tag, fn, *args):
    fn(*args)


@override_settings(SITE_BASE_URL='https://example.test')
@mock.patch.object(social, '_in_background', _run_inline)
class InstagramPostTests(TestCase):
    def setUp(self):
        self.calls = []

        def fake_ig(method, path, params):
            self.calls.append((method, path, params))
            if 'refresh_access_token' in path:
                return {'access_token': 'refreshed-token'}
            if path == 'me':
                return {'user_id': 777}
            if path.endswith('/media_publish'):
                return {'id': 'MEDIA1'}
            if path.endswith('/media'):
                return {'id': f'C{len(self.calls)}'}
            return {'status_code': 'FINISHED'}

        patcher = mock.patch.object(social, '_ig_call', side_effect=fake_ig)
        patcher.start()
        self.addCleanup(patcher.stop)

    @mock.patch.dict(os.environ, {'INSTAGRAM_ACCESS_TOKEN': 'seed-token'})
    def test_carousel_posted_and_saved(self):
        listing = _make_listing(photos=2)
        social.publish_new_listing(listing)

        listing.refresh_from_db()
        self.assertEqual(listing.ig_media_id, 'MEDIA1')
        media_posts = [p for m, path, p in self.calls if m == 'POST' and path == '777/media']
        self.assertEqual(len(media_posts), 3)  # 2 carousel items + the carousel itself
        self.assertEqual(media_posts[0]['image_url'], f'https://example.test/og/listing/{listing.id}/ig/0.jpg')
        self.assertEqual(media_posts[2]['media_type'], 'CAROUSEL')
        self.assertIn('52000 y.e', media_posts[2]['caption'])
        self.assertEqual(SiteSetting.get('ig_token'), 'refreshed-token')

    @mock.patch.dict(os.environ, {'INSTAGRAM_ACCESS_TOKEN': 'seed-token'})
    def test_not_posted_twice_or_without_photos(self):
        listing = _make_listing(photos=1)
        social.publish_new_listing(listing)
        listing.refresh_from_db()
        self.calls.clear()
        social.publish_new_listing(listing)
        social.publish_new_listing(_make_listing(photos=0))
        self.assertFalse([c for c in self.calls if c[1].endswith('/media')])

    @mock.patch.dict(os.environ, {'INSTAGRAM_ACCESS_TOKEN': 'seed-token'})
    def test_missed_listings_catch_up_once_instagram_works(self):
        blocked = mock.patch.object(social, '_ig_call', side_effect=RuntimeError(
            'POST 777/media: HTTP 400 {"error":{"message":"API access blocked.","type":"OAuthException"}}'))
        with blocked:
            first, second = _make_listing(photos=1), _make_listing(photos=1)
            for listing in (first, second):
                with self.assertRaises(RuntimeError):  # logged and swallowed on the real background thread
                    social.publish_new_listing(listing)
        _make_listing(photos=0)  # nothing to show - never posted
        self.assertEqual(social.missing_instagram_ids(), [first.id, second.id])
        # still blocked: the run stops at the first refusal
        with blocked, mock.patch.object(social.time, 'sleep'):
            with self.assertRaises(RuntimeError):
                social.post_missing_to_instagram(social.missing_instagram_ids(), 'https://example.test')
        social._last_ig_retry = 0
        with mock.patch.object(social.time, 'sleep'):
            social.retry_missing_instagram()
        self.assertEqual(social.missing_instagram_ids(), [])
        social.retry_missing_instagram()  # throttled - no new calls
        self.assertEqual(Listing.objects.exclude(ig_media_id='').count(), 2)

    def test_noop_without_token(self):
        with mock.patch.dict(os.environ, {'INSTAGRAM_ACCESS_TOKEN': ''}):
            social.publish_new_listing(_make_listing())
        self.assertEqual(self.calls, [])

    def test_instagram_image_endpoint_is_4_by_5(self):
        listing = _make_listing(photos=1)
        resp = self.client.get(f'/og/listing/{listing.id}/ig/0.jpg')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(Image.open(io.BytesIO(resp.content)).size, social.IG_IMAGE_SIZE)
        self.assertEqual(self.client.get(f'/og/listing/{listing.id}/ig/5.jpg').status_code, 404)


@override_settings(SITE_BASE_URL='https://fallback.test', CSRF_TRUSTED_ORIGINS=['https://jizzaxjoy.test'])
@mock.patch.dict(os.environ, {'SITE_BASE_URL': '', 'RENDER_EXTERNAL_URL': ''})
class BaseUrlTests(TestCase):
    def test_follows_trusted_request_origin(self):
        request = RequestFactory().get('/', HTTP_HOST='jizzaxjoy.test', secure=True)
        self.assertEqual(social.base_url_for(request), 'https://jizzaxjoy.test')

    def test_forged_host_ignored(self):
        request = RequestFactory().get('/', HTTP_HOST='evil.example', secure=True)
        self.assertEqual(social.base_url_for(request), 'https://fallback.test')

    def test_explicit_env_wins(self):
        request = RequestFactory().get('/', HTTP_HOST='jizzaxjoy.test', secure=True)
        with mock.patch.dict(os.environ, {'SITE_BASE_URL': 'https://set.test'}), \
                override_settings(SITE_BASE_URL='https://set.test'):
            self.assertEqual(social.base_url_for(request), 'https://set.test')


class UploadCsrfTests(TestCase):
    """The site owner is logged into /panel/ in the same browser as they
    post listings - with a session, DRF enforces CSRF on every write."""

    def setUp(self):
        from django.contrib.auth.models import User
        from django.test import Client
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(User.objects.create_superuser('boss', password='x'))
        self.client.get('/')  # sets the csrftoken cookie, like a real page load
        self.token = self.client.cookies['csrftoken'].value

    def _upload(self, **headers):
        buf = io.BytesIO()
        Image.new('RGB', (40, 30), (1, 2, 3)).save(buf, 'JPEG')
        buf.seek(0)
        buf.name = 'p.jpg'
        return self.client.post('/api/listing-images/', {'images': buf}, **headers)

    def test_upload_without_token_is_rejected(self):
        resp = self._upload()
        self.assertEqual(resp.status_code, 403)
        self.assertIn(b'CSRF', resp.content)

    def test_upload_with_token_works(self):
        resp = self._upload(HTTP_X_CSRFTOKEN=self.token)
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()['ok'])


class PasswordAuthTests(TestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()  # login/sign-up rate limit counters live in the cache

    def _register(self, **overrides):
        data = {'full_name': 'Ali Valiyev', 'phone': '+998 90 123 45 67', 'password': 'uyjoy2026'}
        data.update(overrides)
        return self.client.post('/api/auth/simple-register/', data, content_type='application/json')

    def _login(self, phone, password):
        return self.client.post('/api/auth/login/', {'phone': phone, 'password': password},
                                content_type='application/json')

    def test_register_then_login_with_chosen_password(self):
        resp = self._register()
        self.assertEqual(resp.status_code, 201)
        self.assertNotIn('loginCode', resp.json())
        profile = Profile.objects.get(phone='901234567')
        self.assertTrue(profile.password_hash.startswith('pbkdf2_sha256$300000$'))
        self.assertNotIn('uyjoy2026', profile.password_hash)

        ok = self._login('901234567', 'uyjoy2026')  # any phone format works
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json()['profile']['id'], profile.id)
        self.assertNotIn('password_hash', ok.json()['profile'])
        self.assertEqual(self._login('+998901234567', 'wrong-pass').status_code, 400)
        self.assertEqual(self._login('+998911111111', 'uyjoy2026').status_code, 400)

    def test_short_password_and_duplicate_phone_rejected(self):
        self.assertEqual(self._register(password='123').status_code, 400)
        self.assertEqual(self._register().status_code, 201)
        dup = self._register(full_name='Boshqa Odam')
        self.assertEqual(dup.status_code, 409)
        self.assertIn('Kirish', dup.json()['error'])

    def test_legacy_code_account_logs_in_with_code(self):
        from .views import _hash_login_code
        Profile.objects.create(phone='901112233', username='eski', full_name='Eski User',
                               login_code_hash=_hash_login_code('K7M2X9PQ'))
        self.assertEqual(self._login('+998 90 111 22 33', 'k7m2-x9pq').status_code, 200)
        self.assertEqual(self._login('+998 90 111 22 33', 'K7M2-X9PA').status_code, 400)

    def test_profile_without_credentials_is_claimed_by_registering(self):
        old = Profile.objects.create(phone='905554433', username='tg_user', full_name='')
        resp = self._register(phone='905554433', full_name='Yangi Ism')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()['profile']['id'], old.id)
        self.assertEqual(self._login('905554433', 'uyjoy2026').status_code, 200)


@override_settings(SITE_BASE_URL='https://jizzax-joy.uz')
class SeoTests(TestCase):
    def test_sitemap_lists_every_listing_page(self):
        listing = _make_listing(photos=0)
        body = self.client.get('/sitemap.xml').content.decode()
        self.assertIn('<loc>https://jizzax-joy.uz/</loc>', body)
        self.assertIn(f'<loc>https://jizzax-joy.uz/elon/{listing.id}</loc>', body)

    def test_listing_page_has_its_own_title_and_canonical(self):
        listing = _make_listing(photos=0)
        # opened via the bare server IP - canonical must still be the domain
        body = self.client.get(f'/elon/{listing.id}', HTTP_HOST='46.101.249.199').content.decode()
        self.assertIn('<title>3 xonali kvartira - Jizzax-Joy</title>', body)
        self.assertIn(f'<link rel="canonical" href="https://jizzax-joy.uz/elon/{listing.id}">', body)
        # the "this is the Jizzax-Joy site" block belongs to the home page; a listing describes itself instead
        self.assertNotIn('"@type": "WebSite"', body)
        self.assertIn('"@type": "RealEstateListing"', body)

    def test_homepage_names_the_site(self):
        body = self.client.get('/').content.decode()
        self.assertIn("<title>Jizzax-Joy — uy-joy e'lonlari</title>", body)
        self.assertIn('<link rel="canonical" href="https://jizzax-joy.uz/">', body)
        self.assertIn('"name": "Jizzax-Joy"', body)


class ChannelPostCleanupTests(TestCase):
    def test_any_listing_deletion_removes_its_channel_post(self):
        from . import views
        listing = _make_listing(photos=0, tg_message_ids='101,102')
        with mock.patch.object(views, '_delete_listing_channel_posts') as delete_posts:
            listing.delete()
        delete_posts.assert_called_once()
        self.assertEqual(delete_posts.call_args.args[0].tg_message_ids, '101,102')

    @override_settings(TELEGRAM_BOT_TOKEN='t')
    @mock.patch.dict(os.environ, {'TELEGRAM_CHANNEL_ID': '@kanal'})
    def test_expired_listing_post_is_deleted_from_telegram(self):
        import datetime
        from django.utils import timezone
        from . import views
        SiteSetting.put('listing_expiry_enabled', '1')
        listing = _make_listing(photos=0, tg_message_ids='555')
        Listing.objects.filter(pk=listing.pk).update(stage_started_at=timezone.now() - datetime.timedelta(days=30))
        with mock.patch.object(views, '_telegram_api') as tg, \
                mock.patch('threading.Thread', side_effect=lambda target, daemon: mock.Mock(start=target)):
            views.sweep_expired_listings()
        self.assertFalse(Listing.objects.filter(pk=listing.pk).exists())
        tg.assert_called_once_with('deleteMessage', chat_id='@kanal', message_id=555)


class SiteIconTests(TestCase):
    def test_favicon_is_a_real_icon_not_the_spa_page(self):
        ico = self.client.get('/favicon.ico')
        self.assertEqual(ico.status_code, 200)
        self.assertEqual(ico['Content-Type'], 'image/x-icon')
        png = self.client.get('/favicon-192.png')
        self.assertEqual(png['Content-Type'], 'image/png')
        self.assertEqual(Image.open(io.BytesIO(png.content)).size, (192, 192))
        page = self.client.get('/').content.decode()
        self.assertIn('<link rel="icon" href="/favicon.ico" sizes="48x48">', page)
        self.assertNotIn('Admin tasdiqlagan', page)
        self.assertNotIn('heroEyebrowText', page)  # the "To'g'ridan-to'g'ri egasidan..." chip
        self.assertNotIn('class="vip-sub"', page)
        self.assertNotIn('id="heroSub"', page)
        self.assertNotIn('heroSection', page)
        self.assertIn('<button class="pill-btn cta" id="postAdBtn">', page)


class InstallableAppTests(TestCase):
    def test_manifest_describes_an_installable_app(self):
        resp = self.client.get('/manifest.webmanifest')
        self.assertEqual(resp['Content-Type'], 'application/manifest+json')
        data = resp.json()
        self.assertEqual(data['display'], 'standalone')
        self.assertEqual(data['start_url'], '/')
        sizes = {(i['sizes'], i['purpose']) for i in data['icons']}
        self.assertIn(('512x512', 'maskable'), sizes)
        for icon in data['icons']:
            self.assertEqual(self.client.get(icon['src'])['Content-Type'], 'image/png')
        page = self.client.get('/').content.decode()
        self.assertIn('rel="manifest" href="/manifest.webmanifest"', page)
        self.assertIn("navigator.serviceWorker.register('/sw.js')", page)

    def test_service_worker_served_from_root(self):
        resp = self.client.get('/sw.js')
        self.assertEqual(resp['Content-Type'], 'application/javascript')
        self.assertIn("addEventListener('fetch'", resp.content.decode())

    def test_asset_links_empty_until_configured(self):
        with mock.patch.dict(os.environ, {'ANDROID_APP_PACKAGE': '', 'ANDROID_CERT_SHA256': ''}):
            self.assertEqual(self.client.get('/.well-known/assetlinks.json').json(), [])
        with mock.patch.dict(os.environ, {'ANDROID_APP_PACKAGE': 'uz.jizzaxjoy.app',
                                          'ANDROID_CERT_SHA256': 'aa:bb, CC:DD'}):
            data = self.client.get('/.well-known/assetlinks.json').json()
        self.assertEqual(data[0]['target']['package_name'], 'uz.jizzaxjoy.app')
        self.assertEqual(data[0]['target']['sha256_cert_fingerprints'], ['AA:BB', 'CC:DD'])


@override_settings(TELEGRAM_BOT_TOKEN='t')
@mock.patch.dict(os.environ, {'TELEGRAM_CHANNEL_ID': '@kanal'})
@mock.patch('threading.Thread', side_effect=lambda target, daemon: mock.Mock(start=target))
class OldChannelPostTests(TestCase):
    def test_post_older_than_48h_is_marked_deleted_instead(self, _thread):
        from . import views
        listing = _make_listing(photos=0, tg_message_ids='70,71')
        calls = []

        def fake_api(method, **kw):
            calls.append((method, kw))
            return {'ok': False} if method == 'deleteMessage' else {'ok': True}
        with mock.patch.object(views, '_telegram_api', side_effect=fake_api):
            listing.delete()
        self.assertEqual([c[0] for c in calls], ['deleteMessage', 'deleteMessage', 'editMessageCaption'])
        self.assertEqual(calls[-1][1]['message_id'], 70)
        self.assertIn("o'chirilgan", calls[-1][1]['caption'])

    def test_fresh_post_is_simply_deleted(self, _thread):
        from . import views
        listing = _make_listing(photos=0, tg_message_ids='80')
        with mock.patch.object(views, '_telegram_api', return_value={'ok': True}) as api:
            listing.delete()
        api.assert_called_once_with('deleteMessage', chat_id='@kanal', message_id=80)


class ListingTranslationTests(TestCase):
    def test_language_detection(self):
        self.assertEqual(translate.detect_lang("3 xonali kvartira sotiladi"), 'uz')
        self.assertEqual(translate.detect_lang("Продаётся 3-комнатная квартира"), 'ru')
        self.assertEqual(translate.detect_lang("Уй сотилади, ҳовли катта"), 'uz')  # Uzbek Cyrillic

    def test_new_listing_is_translated_into_the_other_languages(self):
        listing = _make_listing(photos=0)
        listing.refresh_from_db()
        tr = listing.translations
        self.assertEqual(tr['_lang'], 'uz')
        self.assertEqual(tr['ru']['title'], '[ru] 3 xonali kvartira')
        self.assertEqual(tr['en']['title'], '[en] 3 xonali kvartira')
        self.assertNotIn('uz', tr)
        data = self.client.get(f'/api/listings/{listing.id}/').json()
        self.assertEqual(data['translations']['en']['title'], '[en] 3 xonali kvartira')

    def test_only_retranslated_when_the_text_changes(self):
        listing = _make_listing(photos=0)
        with mock.patch.object(translate, '_call', side_effect=lambda t, s, d: f'<{d}> {t}') as call:
            Listing.objects.get(pk=listing.pk).save()          # nothing changed
            self.assertEqual(call.call_count, 0)
            listing.refresh_from_db()
            listing.title = 'Hovli sotiladi'
            listing.save()
            self.assertGreater(call.call_count, 0)
        listing.refresh_from_db()
        self.assertEqual(listing.translations['ru']['title'], '<ru> Hovli sotiladi')

    def test_long_text_is_sent_in_pieces(self):
        long_desc = ' '.join(['Bu juda uzun tavsif jumlasi.'] * 40)
        pieces = translate._chunks(long_desc)
        self.assertGreater(len(pieces), 1)
        self.assertTrue(all(len(p) <= translate.CHUNK for p in pieces))
        self.assertEqual(' '.join(pieces), long_desc)

    def test_quota_exhausted_leaves_listing_untranslated_for_retry(self):
        with mock.patch.object(translate, '_call', side_effect=translate.QuotaExceeded()):
            with self.assertRaises(translate.QuotaExceeded):
                _make_listing(photos=0)
        listing = Listing.objects.latest('id')
        self.assertTrue(translate.needs_translation(listing))


class OptionalConditionTests(TestCase):
    def test_listing_without_condition_is_accepted(self):
        _login_as(self.client, 'ali')
        resp = self.client.post('/api/listings/', {
            'title': 'Hovli', 'desc': '', 'price': '50000', 'currency': 'ye', 'district': 'Zomin tumani',
            'lat': 39.96, 'lng': 68.39, 'type': 'Hovli/dacha', 'type_key': 'hovli', 'seller': 'ali',
            'deal': 'sotuv', 'condition': '', 'repair': '', 'floor': '', 'area': 110,
        }, content_type='application/json')
        self.assertEqual(resp.status_code, 201, resp.content)
        self.assertEqual(Listing.objects.get(pk=resp.json()['id']).condition, '')


PAYME_SETTINGS = dict(PAYME_MERCHANT_ID='m123', PAYME_KEY='test-key', PAYME_TEST_MODE=True,
                      CLICK_SERVICE_ID='77', CLICK_MERCHANT_ID='88', CLICK_SECRET_KEY='click-secret')
LISTING_PAYLOAD = {
    'title': 'Hovli', 'desc': '', 'price': '50000', 'currency': 'ye', 'district': 'Zomin tumani',
    'lat': 39.96, 'lng': 68.39, 'type': 'Hovli/dacha', 'type_key': 'hovli', 'seller': 'ali',
    'deal': 'sotuv', 'condition': '', 'repair': '', 'floor': '', 'area': 110,
}


@override_settings(**PAYME_SETTINGS)
class PaymeTests(TestCase):
    def rpc(self, method, params, key='test-key'):
        auth = 'Basic ' + base64.b64encode(f'Paycom:{key}'.encode()).decode()
        return self.client.post('/api/payments/payme/', {'id': 1, 'method': method, 'params': params},
                                content_type='application/json', HTTP_AUTHORIZATION=auth).json()

    def start_vip(self):
        _login_as(self.client, 'ali')
        resp = self.client.post('/api/payments/create-checkout-session/', {
            'tier': 'vip', 'provider': 'payme', 'listing': LISTING_PAYLOAD}, content_type='application/json')
        self.assertEqual(resp.status_code, 200, resp.content)
        url = resp.json()['url']
        self.assertTrue(url.startswith('https://checkout.test.paycom.uz/'))
        params = base64.b64decode(url.rsplit('/', 1)[1]).decode()
        self.assertIn('m=m123;', params)
        self.assertIn(';a=10000000;', params)  # 100 000 so'm in tiyin
        return UzPayment.objects.get()

    def test_full_payment_creates_the_vip_listing_once(self):
        order = self.start_vip()
        account = {'order_id': str(order.pk)}
        self.assertEqual(self.rpc('CheckPerformTransaction', {'amount': 10000000, 'account': account})['result'], {'allow': True})
        created = self.rpc('CreateTransaction', {'id': 'p1', 'time': 1, 'amount': 10000000, 'account': account})['result']
        self.assertEqual(created['state'], 1)
        self.assertFalse(Listing.objects.exists())
        self.assertEqual(self.rpc('PerformTransaction', {'id': 'p1'})['result']['state'], 2)
        self.assertEqual(self.rpc('PerformTransaction', {'id': 'p1'})['result']['state'], 2)  # retry is a no-op
        self.assertEqual(Listing.objects.count(), 1)
        self.assertTrue(Listing.objects.get().vip)
        confirm = self.client.get('/api/payments/confirm/?session_id=' + order.session_id).json()
        self.assertTrue(confirm['ok'])
        # paid now - a second payment for the same order is refused
        self.assertEqual(self.rpc('CheckPerformTransaction', {'amount': 10000000, 'account': account})['error']['code'], -31051)
        # performed = service delivered, can't be cancelled
        self.assertEqual(self.rpc('CancelTransaction', {'id': 'p1', 'reason': 5})['error']['code'], -31007)

    def test_wrong_key_amount_or_order_is_refused(self):
        order = self.start_vip()
        account = {'order_id': str(order.pk)}
        self.assertEqual(self.rpc('CheckPerformTransaction', {'amount': 10000000, 'account': account}, key='bad')['error']['code'], -32504)
        self.assertEqual(self.rpc('CheckPerformTransaction', {'amount': 100, 'account': account})['error']['code'], -31001)
        self.assertEqual(self.rpc('CheckPerformTransaction', {'amount': 10000000, 'account': {'order_id': '999'}})['error']['code'], -31050)
        self.assertEqual(self.rpc('CheckTransaction', {'id': 'nope'})['error']['code'], -31003)

    def test_cancelled_transaction_stays_visible_and_order_can_be_paid_again(self):
        order = self.start_vip()
        account = {'order_id': str(order.pk)}
        self.rpc('CreateTransaction', {'id': 'p1', 'time': 1, 'amount': 10000000, 'account': account})
        # a second transaction while the first is open is refused
        self.assertEqual(self.rpc('CreateTransaction', {'id': 'p2', 'time': 2, 'amount': 10000000, 'account': account})['error']['code'], -31052)
        self.assertEqual(self.rpc('CancelTransaction', {'id': 'p1', 'reason': 3})['result']['state'], -1)
        self.assertEqual(self.rpc('CheckTransaction', {'id': 'p1'})['result']['state'], -1)
        self.assertEqual(self.rpc('PerformTransaction', {'id': 'p1'})['error']['code'], -31008)
        self.assertFalse(Listing.objects.exists())
        self.assertEqual(self.rpc('CreateTransaction', {'id': 'p2', 'time': 2, 'amount': 10000000, 'account': account})['result']['state'], 1)
        statement = self.rpc('GetStatement', {'from': 0, 'to': 10})['result']['transactions']
        self.assertEqual([t['id'] for t in statement], ['p1', 'p2'])

    def test_balance_topup_in_soum(self):
        profile = _login_as(self.client, 'vali', balance_cents=0)
        with mock.patch('listings.views._usd_uzs_rate', return_value=12650.0):
            resp = self.client.post('/api/payments/create-balance-topup-session/', {
                'provider': 'payme', 'profile_id': profile.id, 'amount_cents': 500}, content_type='application/json')
        self.assertEqual(resp.status_code, 200, resp.content)
        order = UzPayment.objects.get()
        self.assertEqual(order.amount_uzs, 63300)  # $5 x 12 650, rounded up to 100 so'm
        account = {'order_id': str(order.pk)}
        self.rpc('CreateTransaction', {'id': 't1', 'time': 1, 'amount': 6330000, 'account': account})
        self.rpc('PerformTransaction', {'id': 't1'})
        profile.refresh_from_db()
        self.assertEqual(profile.balance_cents, 500)

    def test_config_shows_provider_only_when_keys_are_set(self):
        self.assertEqual(self.client.get('/api/payments/config/').json()['uzProviders'], {'payme': True, 'click': True, 'transfer': False})
        with override_settings(PAYME_KEY='', CLICK_SECRET_KEY=''):
            self.assertEqual(self.client.get('/api/payments/config/').json()['uzProviders'], {'payme': False, 'click': False, 'transfer': False})
            resp = self.client.post('/api/payments/create-checkout-session/', {
                'tier': 'vip', 'provider': 'payme', 'listing': LISTING_PAYLOAD}, content_type='application/json')
            self.assertEqual(resp.status_code, 503)


@override_settings(**PAYME_SETTINGS)
class ClickTests(TestCase):
    def call(self, order, action, amount='35000', prepare_id='', trans='c1', error='0', secret='click-secret'):
        sign_time = '2026-10-06 15:00:00'
        sign = hashlib.md5(f'{trans}77{secret}{order.pk}{prepare_id}{amount}{action}{sign_time}'.encode()).hexdigest()
        data = {'click_trans_id': trans, 'service_id': '77', 'click_paydoc_id': 'd1', 'merchant_trans_id': str(order.pk),
                'amount': amount, 'action': str(action), 'error': error, 'error_note': '', 'sign_time': sign_time,
                'sign_string': sign}
        if action == 1:
            data['merchant_prepare_id'] = prepare_id
        return self.client.post('/api/payments/click/', data).json()

    def start_top(self):
        _login_as(self.client, 'ali')
        resp = self.client.post('/api/payments/create-checkout-session/', {
            'tier': 'top', 'provider': 'click', 'listing': LISTING_PAYLOAD}, content_type='application/json')
        url = resp.json()['url']
        self.assertTrue(url.startswith('https://my.click.uz/services/pay?'))
        self.assertIn('amount=35000', url)
        return UzPayment.objects.get()

    def test_prepare_then_complete_creates_the_top_listing(self):
        order = self.start_top()
        prep = self.call(order, 0)
        self.assertEqual(prep['error'], 0)
        self.assertFalse(Listing.objects.exists())
        done = self.call(order, 1, prepare_id=str(prep['merchant_prepare_id']))
        self.assertEqual(done['error'], 0)
        self.assertTrue(Listing.objects.get().top)
        self.assertEqual(self.call(order, 1, prepare_id=str(order.pk))['error'], -4)  # already paid

    def test_bad_sign_amount_and_failed_payment(self):
        order = self.start_top()
        self.assertEqual(self.call(order, 0, secret='wrong')['error'], -1)
        self.assertEqual(self.call(order, 0, amount='100')['error'], -2)
        self.call(order, 0)
        self.assertEqual(self.call(order, 1, prepare_id=str(order.pk), error='-5017')['error'], -9)
        self.assertFalse(Listing.objects.exists())



class ListingExpiryTests(TestCase):
    def test_expiry_is_off_until_switched_on(self):
        import datetime
        from django.utils import timezone
        from . import views
        vip = _make_listing(photos=0, vip=True, posted_tier='vip')
        Listing.objects.filter(pk=vip.pk).update(stage_started_at=timezone.now() - datetime.timedelta(days=60))
        views.sweep_expired_listings()
        vip.refresh_from_db()
        self.assertTrue(vip.vip)  # still VIP long after its 10 days
        SiteSetting.put('listing_expiry_enabled', '1')
        views.sweep_expired_listings()
        vip.refresh_from_db()
        self.assertFalse(vip.vip)


class VisitorCounterTests(TestCase):
    def visit(self, vid, **extra):
        return self.client.post('/api/visit/', dict({'visitor_id': vid}, **extra), content_type='application/json',
                                HTTP_USER_AGENT='Mozilla/5.0 (Linux; Android 14) Mobile')

    def test_guest_then_signed_in_visitor(self):
        Profile.objects.create(username='ali')
        self.assertEqual(self.visit('guest-0001').status_code, 200)
        self.visit('guest-0001')
        self.visit('guest-0001', ping=True)  # "still here" ping is not a page view
        self.visit('user-0003', username='ali')  # a claimed username without a login stays a guest
        _login_as(self.client, 'ali')
        self.visit('user-0002')
        self.assertEqual(self.visit('bad id!').status_code, 400)

        guest = Visitor.objects.get(visitor_id='guest-0001')
        self.assertEqual((guest.username, guest.page_views, guest.device), ('', 2, 'Telefon'))
        self.assertEqual(Visitor.objects.get(visitor_id='user-0002').username, 'ali')
        self.assertEqual(Profile.objects.count(), 1)  # guests never become profiles

        from django.contrib.auth.models import User
        User.objects.create_user('boss', password='pw-123456', is_staff=True)
        self.client.login(username='boss', password='pw-123456')
        data = self.client.get('/api/admin/visitors/').json()
        self.assertEqual(data['guests'], 2)  # the signed-in one is not listed
        self.assertEqual(sorted(r['guestId'] for r in data['recent']), ['GUEST-', 'USER-0'])

    def test_visitor_list_is_admin_only(self):
        self.assertIn(self.client.get('/api/admin/visitors/').status_code, (401, 403))


class FreeTiersTests(TestCase):
    def post_vip(self):
        _login_as(self.client, 'ali')
        return self.client.post('/api/listings/', dict(LISTING_PAYLOAD, vip=True), content_type='application/json')

    def test_vip_needs_payment_unless_tiers_are_free(self):
        before = Listing.objects.count()
        resp = self.post_vip()
        self.assertEqual(resp.status_code, 402)  # not paid for: sent to payment, nothing is posted
        self.assertTrue(resp.json()['payment_required'])
        self.assertEqual(Listing.objects.count(), before)
        SiteSetting.put('tiers_free', '1')
        self.assertTrue(self.client.get('/api/payments/config/').json()['tiersFree'])
        resp = self.post_vip()
        listing = Listing.objects.get(pk=resp.json()['id'])
        self.assertTrue(listing.vip)
        self.assertEqual(listing.posted_tier, 'vip')

    def test_edit_cannot_sneak_in_a_tier_and_free_upgrade_is_gated(self):
        listing = _make_listing(photos=0)
        _login_as(self.client, 'ali')
        self.client.patch(f'/api/listings/{listing.id}/', {'vip': True, 'title': 'Yangi'}, content_type='application/json')
        listing.refresh_from_db()
        self.assertEqual((listing.vip, listing.title), (False, 'Yangi'))
        url = f'/api/listings/{listing.id}/upgrade-tier/free/'
        self.assertEqual(self.client.post(url, {'tier': 'top', 'seller': 'ali'}, content_type='application/json').status_code, 402)
        SiteSetting.put('tiers_free', '1')
        _login_as(self.client, 'vali')  # not the owner, whatever 'seller' says
        self.assertEqual(self.client.post(url, {'tier': 'top', 'seller': 'ali'}, content_type='application/json').status_code, 403)
        _login_as(self.client, 'ali')
        self.assertTrue(self.client.post(url, {'tier': 'top', 'seller': 'ali'}, content_type='application/json').json()['ok'])
        listing.refresh_from_db()
        self.assertTrue(listing.top)


class CadastreCheckTests(TestCase):
    def _post_listing(self, **extra):
        Profile.objects.create(phone='901234567', username='ali', full_name='Ali Valiyev')
        _login_as(self.client, 'ali')
        payload = {
            'title': 'Uy', 'price': '1000', 'district': 'Jizzax shahri', 'lat': 40.1, 'lng': 67.8,
            'type': 'Kvartira', 'type_key': 'kvartira', 'seller': 'ali', 'phone': '+998901234567',
            'area': 50, 'owner': True,
        }
        payload.update(extra)
        resp = self.client.post('/api/listings/', payload, content_type='application/json')
        self.assertEqual(resp.status_code, 201)
        return resp.json()

    def test_number_is_private_and_goes_to_admin_queue(self):
        data = self._post_listing(cadastre_number='10:09:03:02:01:0123')
        self.assertNotIn('cadastre', str(data).lower())
        self.assertFalse(data['ownership_verified'])
        check = CadastreCheck.objects.get(listing_id=data['id'])
        self.assertEqual(check.status, 'pending')
        self.assertEqual(check.cadastre_number, '10:09:03:02:01:0123')
        page = self.client.get('/api/listings/').content.decode()
        self.assertNotIn('10:09:03:02:01:0123', page)

    def test_invalid_number_is_ignored(self):
        data = self._post_listing(cadastre_number='abc')
        self.assertFalse(CadastreCheck.objects.filter(listing_id=data['id']).exists())

    def test_matching_owner_is_approved_automatically(self):
        with mock.patch('listings.cadastre.lookup', return_value={'owner': "VALIYEV ALI", 'address': 'x', 'area': 50}):
            data = self._post_listing(cadastre_number='10:09:03:02:01:0123')
        self.assertEqual(CadastreCheck.objects.get(listing_id=data['id']).status, 'approved')
        self.assertTrue(self.client.get('/api/listings/%d/' % data['id']).json()['ownership_verified'])

    def test_other_owner_waits_for_admin(self):
        with mock.patch('listings.cadastre.lookup', return_value={'owner': "KARIMOV BOBUR", 'address': 'x', 'area': 50}):
            data = self._post_listing(cadastre_number='10:09:03:02:01:0123')
        check = CadastreCheck.objects.get(listing_id=data['id'])
        self.assertEqual(check.status, 'pending')
        self.assertIn('mos kelmadi', check.reason)

    def test_admin_can_approve_and_non_admin_cannot(self):
        data = self._post_listing(cadastre_number='10:09:03:02:01:0123')
        check = CadastreCheck.objects.get(listing_id=data['id'])
        url = '/api/admin/cadastre-checks/%d/decide/' % check.id
        self.assertIn(self.client.post(url, {'decision': 'approve'}, content_type='application/json').status_code, (401, 403))
        self.assertIn(self.client.get('/api/admin/cadastre-checks/').status_code, (401, 403))
        from django.contrib.auth import get_user_model
        admin = get_user_model().objects.create_user('adm', password='pw', is_staff=True)
        self.client.force_login(admin)
        self.assertEqual(len(self.client.get('/api/admin/cadastre-checks/').json()), 1)
        self.assertEqual(self.client.post(url, {'decision': 'approve'}, content_type='application/json').status_code, 200)
        self.assertTrue(Listing.objects.get(pk=data['id']).ownership_verified)

    def test_same_number_from_another_user_is_flagged(self):
        first = self._post_listing(cadastre_number='10:09:03:02:01:0123')
        Profile.objects.create(phone='909999999', username='vali', full_name='Vali Aliyev')
        _login_as(self.client, 'vali')
        payload = {'title': 'Uy2', 'price': '1', 'district': 'Jizzax shahri', 'lat': 40.1, 'lng': 67.8,
                   'type': 'Kvartira', 'type_key': 'kvartira', 'seller': 'vali', 'phone': '+998909999999',
                   'area': 50, 'owner': True, 'cadastre_number': '10:09:03:02:01:0123'}
        second = self.client.post('/api/listings/', payload, content_type='application/json').json()
        self.assertIn('boshqa foydalanuvchi', CadastreCheck.objects.get(listing_id=second['id']).reason)


class SupportMessagesTests(TestCase):
    def _send(self, sender, receiver, text='salom'):
        return self.client.post('/api/messages/send/', {'sender': sender, 'receiver': receiver, 'text': text},
                                content_type='application/json')

    def _admin(self):
        from django.contrib.auth import get_user_model
        return get_user_model().objects.create_user('adm', password='pw', is_staff=True)

    def test_user_can_write_to_admin(self):
        _login_as(self.client, 'ali')
        self.assertEqual(self._send('ali', 'Jizzax-Joy', 'Savolim bor').status_code, 201)

    def test_only_admin_can_send_as_admin(self):
        self.assertEqual(self._send('Jizzax-Joy', 'ali').status_code, 403)
        self.assertEqual(self._send('jizzax-joy', 'ali').status_code, 403)
        self.client.force_login(self._admin())
        self.assertEqual(self._send('Jizzax-Joy', 'ali', 'Javob').status_code, 201)

    def test_only_admin_can_read_admin_inbox(self):
        _login_as(self.client, 'ali')
        self._send('ali', 'Jizzax-Joy', 'Savolim bor')
        self.assertEqual(self.client.get('/api/messages/conversations/?me=Jizzax-Joy').status_code, 403)
        self.assertEqual(self.client.get('/api/messages/thread/?me=Jizzax-Joy&with=ali').status_code, 403)
        # the user still sees their own side of it
        self.assertEqual(len(self.client.get('/api/messages/thread/?me=ali&with=Jizzax-Joy').json()), 1)
        self.client.force_login(self._admin())
        convs = self.client.get('/api/messages/conversations/?me=Jizzax-Joy').json()
        self.assertEqual(convs[0]['username'], 'ali')
        self.assertEqual(convs[0]['unread'], 1)
        thread = self.client.get('/api/messages/thread/?me=Jizzax-Joy&with=ali').json()
        self.assertEqual(thread[0]['text'], 'Savolim bor')

    def test_nobody_can_register_the_admin_name(self):
        # profiles aren't created through this endpoint by users at all
        resp = self.client.post('/api/profiles/', {'username': 'jizzax-joy', 'full_name': 'X', 'phone': '901112233'},
                                content_type='application/json')
        self.assertEqual(resp.status_code, 403)
        me = _login_as(self.client, 'ali')
        resp = self.client.patch(f'/api/profiles/{me.id}/', {'username': 'jizzax-joy'}, content_type='application/json')
        self.assertEqual(resp.status_code, 400)


class LegalPagesTests(TestCase):
    def test_pages_render_with_prices_cards_and_contacts(self):
        offer = self.client.get('/oferta/').content.decode()
        self.assertIn('35 000', offer)
        self.assertIn('100 000', offer)
        self.assertIn('+998 50 179 52 82', offer)
        privacy = self.client.get('/maxfiylik/').content.decode()
        self.assertIn('Maxfiylik siyosati', privacy)
        pay = self.client.get('/tolov/').content.decode()
        for card in ('VISA', 'Mastercard', 'HUMO', 'UZCARD'):
            self.assertIn(card, pay)

    @override_settings(LEGAL_SELLER_ID='123456789', LEGAL_EMAIL='info@example.uz')
    def test_seller_details_shown_only_when_set(self):
        page = self.client.get('/oferta/').content.decode()
        self.assertIn('123456789', page)
        self.assertIn('info@example.uz', page)

    def test_footer_links_to_the_pages(self):
        home = self.client.get('/').content.decode()
        for url in ('/oferta/', '/maxfiylik/', '/tolov/'):
            self.assertIn('href="%s"' % url, home)


@override_settings(TRANSFER_CARD_NUMBER='4242424242424242', TRANSFER_CARD_HOLDER='Test Egasi')
class CardTransferTests(TestCase):
    def start(self):
        _login_as(self.client, 'ali')
        resp = self.client.post('/api/payments/create-checkout-session/', {
            'tier': 'vip', 'provider': 'transfer', 'listing': LISTING_PAYLOAD}, content_type='application/json')
        self.assertEqual(resp.status_code, 200, resp.content)
        return resp.json()['url'], UzPayment.objects.get()

    def test_transfer_flow_and_admin_confirmation(self):
        url, payment = self.start()
        self.assertEqual(url, f'/tolov/karta/{payment.session_id}/')
        self.assertEqual(payment.amount_uzs, 100000)
        page = self.client.get(url)
        self.assertContains(page, '4242 4242 4242 4242')
        self.assertContains(page, '100 000 so')
        # a receipt is required
        self.assertEqual(self.client.post(url, {'payer_note': 'Vali 1234'}).status_code, 400)
        payment.refresh_from_db()
        self.assertEqual(payment.receipt, '')
        resp = self.client.post(url, {'payer_note': 'Vali 1234', 'receipt': self._receipt()})
        self.assertContains(resp, 'Chek yuborildi')
        payment.refresh_from_db()
        self.assertEqual(payment.payer_note, 'Vali 1234')
        self.assertTrue(payment.receipt.startswith('data:image/'))
        # not paid yet: nothing created, confirm says pending
        self.assertEqual(Listing.objects.count(), 0)
        self.assertEqual(self.client.get('/api/payments/confirm/', {'session_id': payment.session_id}).json()['status'], 'pending')
        # owner sees the receipt in admin and confirms -> listing appears, flagged VIP
        self._admin_login()
        self.assertContains(self.client.get(f'/admin/listings/uzpayment/{payment.pk}/change/'), payment.receipt[:40])
        self._confirm(payment)
        payment.refresh_from_db()
        self.assertTrue(payment.paid)
        self.assertTrue(Listing.objects.get().vip)

    def _receipt(self):
        buf = io.BytesIO()
        Image.new('RGB', (60, 90), (240, 240, 240)).save(buf, 'PNG')
        buf.seek(0)
        buf.name = 'chek.png'
        return buf

    def _admin_login(self):
        from django.contrib.auth import get_user_model
        get_user_model().objects.create_superuser('boss', 'b@x.uz', 'pw12345678')
        self.client.login(username='boss', password='pw12345678')

    def _confirm(self, payment):
        return self.client.post('/admin/listings/uzpayment/', {
            'action': 'confirm_transfers', '_selected_action': [payment.pk]}, follow=True)

    def test_no_listing_without_receipt_even_if_admin_confirms(self):
        _url, payment = self.start()
        self._admin_login()
        self.assertContains(self._confirm(payment), 'Chek yuborilmagani uchun')
        payment.refresh_from_db()
        self.assertFalse(payment.paid)
        self.assertEqual(Listing.objects.count(), 0)

    def test_only_the_payer_can_send_the_receipt(self):
        url, payment = self.start()  # placed by 'ali'
        _login_as(self.client, 'vali')
        self.assertEqual(self.client.post(url, {'receipt': self._receipt()}).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.post(url, {'receipt': self._receipt()}).status_code, 403)
        payment.refresh_from_db()
        self.assertEqual(payment.receipt, '')

    def test_panel_lists_receipt_and_approve_posts_the_listing(self):
        from .models import Message
        url, payment = self.start()  # placed by 'ali'
        self.client.post(url, {'receipt': self._receipt(), 'payer_note': 'Ali 4242'})
        # not for regular users
        self.assertEqual(self.client.get('/api/admin/payments/').status_code, 403)
        self.assertEqual(self.client.post(f'/api/admin/payments/{payment.pk}/decide/', {'decision': 'approve'},
                                          content_type='application/json').status_code, 403)
        self.assertEqual(Listing.objects.count(), 0)
        self._admin_login()
        rows = self.client.get('/api/admin/payments/').json()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]['payer'], rows[0]['amountUzs'], rows[0]['note'], rows[0]['title']),
                         ('ali', 100000, 'Ali 4242', 'Hovli'))
        self.assertTrue(rows[0]['receipt'].startswith('data:image/'))
        resp = self.client.post(f'/api/admin/payments/{payment.pk}/decide/', {'decision': 'approve'},
                                content_type='application/json')
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertTrue(Listing.objects.get().vip)
        self.assertEqual(self.client.get('/api/admin/payments/').json(), [])
        # a second click does nothing
        self.assertEqual(self.client.post(f'/api/admin/payments/{payment.pk}/decide/', {'decision': 'approve'},
                                          content_type='application/json').status_code, 404)
        self.assertEqual(Listing.objects.count(), 1)
        self.assertTrue(Message.objects.filter(receiver='ali', text__contains='tasdiqlandi').exists())

    def test_panel_cannot_approve_without_receipt_and_can_reject(self):
        from .models import Message
        url, payment = self.start()
        self._admin_login()
        resp = self.client.post(f'/api/admin/payments/{payment.pk}/decide/', {'decision': 'approve'},
                                content_type='application/json')
        self.assertEqual(resp.status_code, 400)
        resp = self.client.post(f'/api/admin/payments/{payment.pk}/decide/', {'decision': 'reject'},
                                content_type='application/json')
        self.assertEqual(resp.status_code, 200)
        payment.refresh_from_db()
        self.assertIsNotNone(payment.rejected_at)
        self.assertFalse(payment.paid)
        self.assertEqual(Listing.objects.count(), 0)
        self.assertEqual(self.client.get('/api/admin/payments/').json(), [])
        self.assertTrue(Message.objects.filter(receiver='ali', text__contains='tasdiqlanmadi').exists())
        # a rejected order can't be revived by uploading a receipt afterwards
        _login_as(self.client, 'ali')
        self.assertContains(self.client.get(url), "To'lov tasdiqlanmadi")
        self.client.post(url, {'receipt': self._receipt()})
        payment.refresh_from_db()
        self.assertEqual(payment.receipt, '')

    def test_non_image_receipt_is_refused(self):
        url, payment = self.start()
        bad = io.BytesIO(b'not an image')
        bad.name = 'chek.png'
        self.assertContains(self.client.post(url, {'receipt': bad}), "Rasmni o&#x27;qib bo&#x27;lmadi", status_code=400)
        payment.refresh_from_db()
        self.assertEqual(payment.receipt, '')

    def test_hidden_until_card_number_is_set(self):
        with override_settings(TRANSFER_CARD_NUMBER=''):
            resp = self.client.post('/api/payments/create-checkout-session/', {
                'tier': 'vip', 'provider': 'transfer', 'listing': LISTING_PAYLOAD}, content_type='application/json')
            self.assertEqual(resp.status_code, 503)
            self.assertFalse(self.client.get('/api/payments/config/').json()['uzProviders']['transfer'])


class SessionAuthTests(TestCase):
    """Who a request comes from is decided by the login session, never by
    a username/profile_id the browser puts in the request."""

    def setUp(self):
        from django.core.cache import cache
        from django.test import Client
        cache.clear()
        self.ali = Profile.objects.create(phone='901234567', username='ali', full_name='Ali', balance_cents=5000)
        self.vali = Profile.objects.create(phone='907654321', username='vali', full_name='Vali', balance_cents=5000)
        self.client = Client(enforce_csrf_checks=True)
        self.client.get('/')
        self.token = self.client.cookies['csrftoken'].value

    def _as(self, profile):
        session = self.client.session
        session['profile_id'] = profile.id
        session.save()

    def _post(self, url, data, method='post'):
        return getattr(self.client, method)(url, data, content_type='application/json',
                                            HTTP_X_CSRFTOKEN=self.token)

    def _listing_payload(self, **extra):
        data = {'title': 'Uy', 'price': '100', 'district': 'Jizzax', 'lat': 40.1, 'lng': 67.8,
                'type': 'Kvartira', 'type_key': 'kvartira', 'seller': 'vali', 'vip': True, 'top': True}
        data.update(extra)
        return data

    def test_login_sets_session_and_me_works(self):
        from django.contrib.auth.hashers import make_password
        self.ali.password_hash = make_password('parol123')
        self.ali.save()
        self.assertEqual(self.client.get('/api/auth/me/').status_code, 401)
        self.assertEqual(self._post('/api/auth/login/', {'phone': '901234567', 'password': 'parol123'}).status_code, 200)
        self.assertEqual(self.client.get('/api/auth/me/').json()['profile']['id'], self.ali.id)
        self._post('/api/auth/logout/', {})
        self.assertEqual(self.client.get('/api/auth/me/').status_code, 401)

    def test_create_listing_needs_login_and_ignores_vip_and_seller(self):
        self.assertEqual(self._post('/api/listings/', self._listing_payload()).status_code, 401)
        self._as(self.ali)
        # a paid tier nobody paid for is refused (the page then goes to payment), nothing is posted
        resp = self._post('/api/listings/', self._listing_payload())
        self.assertEqual(resp.status_code, 402, resp.content)
        self.assertEqual(Listing.objects.count(), 0)
        resp = self._post('/api/listings/', self._listing_payload(vip=False, top=False))
        self.assertEqual(resp.status_code, 201, resp.content)
        listing = Listing.objects.get(pk=resp.json()['id'])
        self.assertEqual((listing.seller, listing.vip, listing.top, listing.posted_tier), ('ali', False, False, 'regular'))

    def test_writes_without_csrf_token_rejected(self):
        self._as(self.ali)
        resp = self.client.post('/api/listings/', self._listing_payload(), content_type='application/json')
        self.assertEqual(resp.status_code, 403)

    def test_patch_cannot_make_listing_vip_or_change_seller(self):
        listing = _make_listing(photos=0)  # seller='ali'
        self._as(self.ali)
        resp = self._post(f'/api/listings/{listing.id}/',
                          {'vip': True, 'top': True, 'title': 'Yangi', 'seller': 'vali'}, 'patch')
        self.assertEqual(resp.status_code, 200)
        listing.refresh_from_db()
        self.assertEqual((listing.title, listing.vip, listing.top, listing.seller), ('Yangi', False, False, 'ali'))

    def test_only_owner_edits_deletes_or_upgrades(self):
        listing = _make_listing(photos=0)  # seller='ali'
        self._as(self.vali)
        self.assertEqual(self._post(f'/api/listings/{listing.id}/', {'title': 'X'}, 'patch').status_code, 403)
        self.assertEqual(self._post(f'/api/listings/{listing.id}/', {'seller': 'ali'}, 'delete').status_code, 403)
        resp = self._post(f'/api/listings/{listing.id}/upgrade-tier/balance/', {'tier': 'top', 'seller': 'ali'})
        self.assertEqual(resp.status_code, 403)
        self._as(self.ali)
        self.assertEqual(self._post(f'/api/listings/{listing.id}/', {}, 'delete').status_code, 204)

    def test_balance_upgrade_spends_own_balance_only(self):
        listing = _make_listing(photos=0)  # seller='ali'
        self._as(self.ali)
        resp = self._post(f'/api/listings/{listing.id}/upgrade-tier/balance/',
                          {'tier': 'top', 'profile_id': self.vali.id})
        self.assertEqual(resp.status_code, 200, resp.content)
        self.ali.refresh_from_db()
        self.vali.refresh_from_db()
        self.assertEqual(self.ali.balance_cents, 5000 - 280)
        self.assertEqual(self.vali.balance_cents, 5000)

    def test_listing_from_balance_uses_session_profile(self):
        self._as(self.ali)
        resp = self._post('/api/payments/create-listing-from-balance/',
                          {'tier': 'vip', 'profile_id': self.vali.id, 'listing': self._listing_payload()})
        self.assertEqual(resp.status_code, 200, resp.content)
        listing = Listing.objects.get(pk=resp.json()['listing']['id'])
        self.assertEqual((listing.seller, listing.vip, listing.posted_tier), ('ali', True, 'vip'))
        self.vali.refresh_from_db()
        self.assertEqual(self.vali.balance_cents, 5000)

    def test_paid_plan_is_a_pack_of_placements(self):
        # buying TOP from the balance: this listing takes one TOP, 2 TOP + 2 VIP stay
        self._as(self.ali)
        resp = self._post('/api/payments/create-listing-from-balance/', {'tier': 'top', 'listing': self._listing_payload()})
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual((resp.json()['profile']['top_credits'], resp.json()['profile']['vip_credits']), (2, 2))
        # a stored placement posts the next VIP listing with no payment
        balance = Profile.objects.get(pk=self.ali.pk).balance_cents
        resp = self._post('/api/listings/', dict(self._listing_payload(), vip=True))
        self.assertEqual(resp.status_code, 201, resp.content)
        listing = Listing.objects.get(pk=resp.json()['id'])
        self.assertEqual((listing.vip, listing.posted_tier), (True, 'vip'))
        self.ali.refresh_from_db()
        self.assertEqual((self.ali.top_credits, self.ali.vip_credits, self.ali.balance_cents), (2, 1, balance))
        cfg = self.client.get('/api/payments/config/').json()
        self.assertEqual(cfg['credits'], {'top': 2, 'vip': 1})
        self.assertEqual(cfg['packs']['vip'], {'top': 5, 'vip': 3})

    def test_placement_upgrades_a_listing_and_runs_out(self):
        listing = _make_listing(photos=0)  # seller='ali'
        self._as(self.ali)
        resp = self._post(f'/api/listings/{listing.id}/upgrade-tier/credit/', {'tier': 'top'})
        self.assertEqual(resp.status_code, 402)
        Profile.objects.filter(pk=self.ali.pk).update(top_credits=1)
        resp = self._post(f'/api/listings/{listing.id}/upgrade-tier/credit/', {'tier': 'top'})
        self.assertEqual(resp.status_code, 200, resp.content)
        listing.refresh_from_db()
        self.ali.refresh_from_db()
        self.assertEqual((listing.top, self.ali.top_credits), (True, 0))
        # nothing left: a plain create asking for TOP is sent to payment, not posted
        before = Listing.objects.count()
        resp = self._post('/api/listings/', dict(self._listing_payload(), top=True))
        self.assertEqual((resp.status_code, Listing.objects.count()), (402, before))
        # and someone else's placements can't be used on this listing
        Profile.objects.filter(pk=self.vali.pk).update(vip_credits=3)
        self._as(self.vali)
        self.assertEqual(self._post(f'/api/listings/{listing.id}/upgrade-tier/credit/', {'tier': 'vip'}).status_code, 403)

    def test_messages_belong_to_session_user(self):
        from .models import Message
        Message.objects.create(sender='vali', receiver='bob', text='maxfiy')
        self._as(self.ali)
        self.assertEqual(self.client.get('/api/messages/thread/?me=vali&with=bob').json(), [])
        resp = self._post('/api/messages/send/', {'sender': 'vali', 'receiver': 'bob', 'text': 'salom'})
        self.assertEqual(resp.json()['sender'], 'ali')

    def test_support_identity_is_admin_only(self):
        from django.conf import settings
        from django.contrib.auth.models import User
        support = settings.SUPPORT_USERNAME
        self._as(self.ali)
        resp = self._post('/api/messages/send/', {'sender': support, 'receiver': 'vali', 'text': 'x'})
        self.assertEqual(resp.status_code, 403)
        self.client.force_login(User.objects.create_superuser('boss', password='x'))
        resp = self._post('/api/messages/send/', {'sender': support, 'receiver': 'vali', 'text': 'Salom'})
        self.assertEqual(resp.status_code, 201, resp.content)
        self.assertEqual(resp.json()['sender'], support)

    def test_profiles_private(self):
        self.assertEqual(self.client.get(f'/api/profiles/{self.vali.id}/').status_code, 404)
        self.assertEqual(self.client.get('/api/profiles/?phone=907654321').status_code, 403)
        self._as(self.ali)
        self.assertEqual(self.client.get(f'/api/profiles/{self.vali.id}/').status_code, 404)
        self.assertEqual(self.client.get(f'/api/profiles/{self.ali.id}/').status_code, 200)
        self.assertEqual(self._post(f'/api/profiles/{self.vali.id}/', {'full_name': 'Hack'}, 'patch').status_code, 404)

    def test_username_cannot_take_someone_elses_or_carry_html(self):
        self._as(self.ali)
        url = f'/api/profiles/{self.ali.id}/'
        self.assertEqual(self._post(url, {'username': 'vali'}, 'patch').status_code, 400)
        self.assertEqual(self._post(url, {'username': '<img src=x>'}, 'patch').status_code, 400)
        self.assertEqual(self._post(url, {'username': 'ali_2', 'email': 'x@gmail.com'}, 'patch').status_code, 200)
        self.ali.refresh_from_db()
        self.assertEqual((self.ali.username, self.ali.email), ('ali_2', None))

    def test_html_stripped_from_listing_text(self):
        self._as(self.ali)
        resp = self._post('/api/listings/', self._listing_payload(title='<img src=x onerror=alert(1)>Uy', vip=False, top=False))
        self.assertEqual(Listing.objects.get(pk=resp.json()['id']).title, 'img src=x onerror=alert(1)Uy')
