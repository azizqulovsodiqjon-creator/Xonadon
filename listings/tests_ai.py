import json
import os
from unittest import mock

from django.core.cache import cache
from django.test import TestCase

from . import ai
from .models import Listing
from .tests import _login_as


def _listing(**kw):
    data = dict(title='Kvartira', price='50000', currency='ye', district='Jizzax shahri', lat=40.1, lng=67.8,
                type='Kvartira', type_key='kvartira', seller='seller', rooms=3, area=80, deal='sotuv')
    data.update(kw)
    return Listing.objects.create(**data)


class AiTestBase(TestCase):
    def setUp(self):
        cache.clear()
        cache.set('usd_uzs_rate', 12500.0, 3600)  # no call to cbu.uz
        self.env = mock.patch.dict(os.environ, {'OPENAI_API_KEY': 'sk-test'})
        self.env.start()
        self.addCleanup(self.env.stop)


class PriceEstimateTests(AiTestBase):
    def test_range_from_comparable_listings_in_the_same_district(self):
        for price in (48000, 50000, 52000, 54000, 56000):
            _listing(price=str(price), area=80)
        _listing(price='999999', area=80)  # outlier is dropped
        _listing(price='30000', area=80, district='Zomin tumani')  # other district not needed
        with mock.patch.object(ai, 'chat', return_value="O'xshash 5 ta e'lon asosida narx 50000–54000 y.e. Yakuniy narxni o'zingiz belgilaysiz.") as chat:
            r = self.client.post('/api/ai/price-estimate/', {'deal': 'sotuv', 'type_key': 'kvartira', 'rooms': 3, 'area': 80,
                                                            'district': 'Jizzax shahri', 'currency': 'ye', 'lang': 'uz'},
                                 content_type='application/json')
        d = r.json()
        self.assertTrue(d['enough'])
        self.assertEqual(d['level'], 'district')
        self.assertEqual(d['count'], 5)
        self.assertEqual(d['mid'], 52000)
        self.assertEqual((d['low'], d['high']), (50000, 54000))
        self.assertEqual(d['perM2'], 650)
        self.assertIn('Yakuniy narxni', d['explanation'])
        self.assertIn('"comparable_listings": 5', chat.call_args.args[0][1]['content'])

    def test_explanation_with_invented_number_is_dropped(self):
        for price in (48000, 50000, 52000):
            _listing(price=str(price))
        with mock.patch.object(ai, 'chat', return_value="Narx 77777 dollar bo'ladi."):
            d = self.client.post('/api/ai/price-estimate/', {'deal': 'sotuv', 'type_key': 'kvartira', 'rooms': 3, 'area': 80,
                                                            'district': 'Jizzax shahri'}, content_type='application/json').json()
        self.assertTrue(d['enough'])
        self.assertIsNone(d['explanation'])

    def test_too_few_listings_gives_no_number(self):
        _listing(price='50000')
        d = self.client.post('/api/ai/price-estimate/', {'deal': 'sotuv', 'type_key': 'kvartira', 'area': 80},
                             content_type='application/json').json()
        self.assertFalse(d['enough'])
        self.assertNotIn('mid', d)

    def _photo(self):
        import base64, io
        from PIL import Image
        from .models import ListingImage
        buf = io.BytesIO()
        Image.new('RGB', (40, 30), (200, 180, 150)).save(buf, 'JPEG')
        return ListingImage.objects.create(image='data:image/jpeg;base64,' + base64.b64encode(buf.getvalue()).decode())

    def test_price_comes_from_the_photos_when_there_are_some(self):
        photo = self._photo()
        answer = json.dumps({'low_usd': 41000, 'typical_usd': 45000, 'high_usd': 49000, 'seen': "Yangi ta'mir, oshxona jihozlangan."})
        with mock.patch.object(ai, 'ask', return_value=answer) as ask:
            d = self.client.post('/api/ai/price-estimate/', {'deal': 'sotuv', 'type_key': 'kvartira', 'rooms': 3, 'area': 80,
                                                             'district': 'Jizzax shahri', 'image_ids': [photo.id]},
                                 content_type='application/json').json()
        self.assertEqual((d['photo']['low'], d['photo']['mid'], d['photo']['high']), (41000, 45000, 49000))
        self.assertEqual(d['photo']['photos'], 1)
        self.assertIn("ta'mir", d['photo']['note'])
        sent = ask.call_args[0][1][1]['content']
        self.assertTrue(any(part.get('type') == 'image_url' for part in sent))

    def test_a_nonsense_photo_answer_is_not_shown(self):
        photo = self._photo()
        answer = json.dumps({'low_usd': 90000, 'typical_usd': 5, 'high_usd': 10, 'seen': ''})
        with mock.patch.object(ai, 'ask', return_value=answer):
            d = self.client.post('/api/ai/price-estimate/', {'deal': 'sotuv', 'type_key': 'kvartira', 'area': 80,
                                                             'image_ids': [photo.id]}, content_type='application/json').json()
        self.assertIsNone(d['photo'])
        self.assertFalse(d['enough'])

    def test_without_photos_the_photo_model_is_not_asked(self):
        with mock.patch.object(ai, 'ask') as ask:
            d = self.client.post('/api/ai/price-estimate/', {'deal': 'sotuv', 'type_key': 'kvartira', 'area': 80},
                                 content_type='application/json').json()
        self.assertIsNone(d['photo'])
        ask.assert_not_called()

    def test_soum_prices_are_converted(self):
        for price in ('600000000', '625000000', '650000000'):
            _listing(price=price, currency='uzs')
        d = ai.estimate_price('sotuv', 'kvartira', 3, 80, 'Jizzax shahri', currency='ye')
        self.assertEqual(d['mid'], 50000)
        d2 = ai.estimate_price('sotuv', 'kvartira', 3, 80, 'Jizzax shahri', currency='uzs')
        self.assertEqual(d2['mid'], 625000000)

    def test_rent_uses_the_whole_price_not_per_square_metre(self):
        for price in ('300', '350', '400'):
            _listing(price=price, deal='ijara')
        d = ai.estimate_price('ijara', 'kvartira', 3, 80, 'Jizzax shahri')
        self.assertEqual(d['mid'], 350)
        self.assertIsNone(d['perM2'])


class DescribeTests(AiTestBase):
    def payload(self):
        return {'title': '3 xonali kvartira', 'type': 'Kvartira', 'deal': 'sotuv', 'rooms': 3, 'area': 80,
                'floor': '4/9', 'district': 'Jizzax shahri', 'repair': 'Evroremont', 'lang': 'uz'}

    def test_requires_login(self):
        r = self.client.post('/api/ai/describe/', self.payload(), content_type='application/json')
        self.assertEqual(r.status_code, 401)

    def test_writes_text_from_the_fields(self):
        _login_as(self.client, 'seller')
        text = "Jizzax shahrida 3 xonali, 80 m² kvartira sotiladi. Uy 9 qavatli, kvartira 4-qavatda. Evroremont qilingan."
        with mock.patch.object(ai, 'chat', return_value=text) as chat:
            r = self.client.post('/api/ai/describe/', self.payload(), content_type='application/json')
        self.assertEqual(r.json(), {'ok': True, 'text': text})
        self.assertIn('Uzbek', chat.call_args.args[0][0]['content'])

    def test_invented_numbers_are_rejected(self):
        _login_as(self.client, 'seller')
        with mock.patch.object(ai, 'chat', return_value="Metroga 500 metr, 2015-yilda qurilgan."):
            r = self.client.post('/api/ai/describe/', self.payload(), content_type='application/json')
        self.assertEqual(r.status_code, 502)

    def test_not_configured(self):
        _login_as(self.client, 'seller')
        with mock.patch.dict(os.environ, {'OPENAI_API_KEY': ''}):
            r = self.client.post('/api/ai/describe/', self.payload(), content_type='application/json')
        self.assertEqual(r.status_code, 503)

    def test_daily_limit(self):
        _login_as(self.client, 'seller')
        with mock.patch.dict(os.environ, {'AI_LIMIT_DESCRIBE': '1'}), mock.patch.object(ai, 'chat', return_value='3 xonali kvartira.'):
            self.assertEqual(self.client.post('/api/ai/describe/', self.payload(), content_type='application/json').status_code, 200)
            self.assertEqual(self.client.post('/api/ai/describe/', self.payload(), content_type='application/json').status_code, 429)


class AssistantTests(AiTestBase):
    def test_turns_a_message_into_filters_and_finds_listings(self):
        good = _listing(title='3 xonali Jizzax', price='45000', rooms=3)
        _listing(title='Qimmat', price='90000', rooms=3)
        _listing(title='Boshqa tuman', price='40000', rooms=3, district='Zomin tumani')
        _listing(title='Sotilgan', price='42000', rooms=3, sold=True)
        answer = json.dumps({'intent': 'search', 'deal': 'sotuv', 'type_key': 'kvartira', 'rooms_min': 3, 'rooms_max': 3,
                             'price_max': 50000, 'currency': 'usd', 'district': 'Jizzax shahri'})
        with mock.patch.object(ai, 'chat', return_value=answer):
            d = self.client.post('/api/ai/assistant/', {'message': 'Jizzaxda 3 xonali kvartira 50 ming dollargacha', 'lang': 'uz'},
                                 content_type='application/json').json()
        self.assertTrue(d['ok'])
        self.assertEqual([x['id'] for x in d['listings']], [good.id])
        self.assertIn('1 ta', d['reply'])

    def test_general_question_gets_a_short_answer(self):
        with mock.patch.object(ai, 'chat', return_value=json.dumps({'intent': 'question', 'answer': "Ipoteka uchun bankka murojaat qiling."})):
            d = self.client.post('/api/ai/assistant/', {'message': 'Ipotekani qanday olaman?'}, content_type='application/json').json()
        self.assertEqual(d['listings'], [])
        self.assertIn('bankka', d['reply'])


class ModerationTests(AiTestBase):
    def setUp(self):
        super().setUp()
        self.sync = mock.patch.dict(os.environ, {'AI_REVIEW_SYNC': '1'})
        self.sync.start()
        self.addCleanup(self.sync.stop)

    def test_rules_and_openai_moderation_flag_a_listing(self):
        flagged = {'results': [{'flagged': True, 'categories': {'harassment': True, 'violence': False}}]}
        with mock.patch.object(ai, 'post_json', return_value=flagged) as pj:
            l = _listing(desc="Oldindan to'lov qiling, t.me/fake_kanal ga yozing")
        l.refresh_from_db()
        self.assertEqual(l.ai_review['status'], 'flagged')
        reasons = ' | '.join(l.ai_review['reasons'])
        self.assertIn('havola', reasons)
        self.assertIn("Oldindan to'lov", reasons)
        self.assertIn('Haqorat', reasons)
        self.assertEqual(pj.call_args.args[0], '/moderations')

    def test_clean_listing_is_ok_and_not_rechecked_without_changes(self):
        clean = {'results': [{'flagged': False, 'categories': {}}]}
        with mock.patch.object(ai, 'post_json', return_value=clean) as pj:
            l = _listing(desc="Yaxshi kvartira, hamma sharoitlari bor.")
            l.views_count = 5
            l.save()
        l.refresh_from_db()
        self.assertEqual(l.ai_review['status'], 'ok')
        self.assertEqual(pj.call_count, 1)

    def test_admin_sees_and_clears_flagged_listings(self):
        from django.contrib.auth.models import User
        with mock.patch.object(ai, 'post_json', return_value={'results': [{'flagged': False}]}):
            l = _listing(title='ARZON KVARTIRA SOTILADI SHOSHILING')
        admin = User.objects.create_user('admin', password='x', is_staff=True)
        self.client.force_login(admin)
        items = self.client.get('/api/admin/ai-reviews/').json()
        self.assertEqual([i['id'] for i in items], [l.id])
        self.assertTrue(self.client.post(f'/api/admin/ai-reviews/{l.id}/decide/', {'decision': 'ok'}, content_type='application/json').json()['ok'])
        self.assertEqual(self.client.get('/api/admin/ai-reviews/').json(), [])

    def test_non_admin_cannot_see_reviews(self):
        self.assertIn(self.client.get('/api/admin/ai-reviews/').status_code, (401, 403))

    def test_review_is_not_in_the_public_listing_api(self):
        with mock.patch.object(ai, 'post_json', return_value={'results': [{'flagged': False}]}):
            l = _listing()
        d = self.client.get(f'/api/listings/{l.id}/').json()
        self.assertNotIn('ai_review', d)


class StatusTests(AiTestBase):
    def test_status(self):
        self.assertTrue(self.client.get('/api/ai/status/').json()['configured'])
        with mock.patch.dict(os.environ, {'OPENAI_API_KEY': ''}):
            d = self.client.get('/api/ai/status/').json()
        self.assertFalse(d['configured'])
        self.assertTrue(d['features']['price'])


def _only(**env):
    """Environment with just these AI settings (the base class adds an OpenAI key by default)."""
    clean = {k: '' for k in ('OPENAI_API_KEY', 'OPENAI_BASE_URL', 'OPENAI_TEXT_MODEL', 'AI_API_KEY', 'AI_PROVIDER', 'AI_MODEL',
                             'AI_BASE_URL', 'AI2_API_KEY', 'AI2_PROVIDER', 'AI2_MODEL', 'AI2_BASE_URL')}
    clean.update(env)
    return mock.patch.dict(os.environ, clean)


def _answer(text):
    return {'choices': [{'message': {'content': text}}]}


def _http_error(status):
    err = ai.AIError(f'HTTP {status}')
    err.status = status
    return err


class ProviderTests(AiTestBase):
    def test_service_is_recognised_from_the_key(self):
        with _only(AI_API_KEY='gsk_abc', AI2_API_KEY='AIzaXYZ', OPENAI_API_KEY='sk-old'):
            found = ai.providers()
        self.assertEqual([p['name'] for p in found], ['groq', 'gemini', 'openai'])
        self.assertEqual(found[0]['base'], 'https://api.groq.com/openai/v1')
        self.assertIn('generativelanguage.googleapis.com', found[1]['base'])

    def test_model_and_address_can_be_overridden(self):
        with _only(AI_API_KEY='key', AI_PROVIDER='groq', AI_MODEL='some-model', AI_BASE_URL='https://example.test/v1/'):
            p = ai.providers()[0]
        self.assertEqual((p['name'], p['model'], p['base']), ('groq', 'some-model', 'https://example.test/v1'))

    def test_status_is_on_with_a_free_key_only(self):
        with _only(AI_API_KEY='gsk_abc'):
            self.assertTrue(self.client.get('/api/ai/status/').json()['configured'])
        with _only():
            self.assertFalse(self.client.get('/api/ai/status/').json()['configured'])

    def test_second_service_answers_when_the_first_is_out_of_allowance(self):
        calls = []

        def fake(path, payload, timeout=60, provider=None):
            calls.append(provider['name'])
            if provider['name'] == 'groq':
                raise _http_error(429)
            return _answer('salom')

        with _only(AI_API_KEY='gsk_abc', AI2_API_KEY='AIzaXYZ'), mock.patch.object(ai, 'post_json', side_effect=fake):
            self.assertEqual(ai.chat([{'role': 'user', 'content': 'hi'}]), 'salom')
            self.assertEqual(ai.chat([{'role': 'user', 'content': 'hi'}]), 'salom')
        # the first service is skipped for a while after it reported its limit
        self.assertEqual(calls, ['groq', 'gemini', 'gemini'])

    def test_all_services_failing_raises(self):
        with _only(AI_API_KEY='gsk_abc'), mock.patch.object(ai, 'post_json', side_effect=_http_error(500)):
            with self.assertRaises(ai.AIError):
                ai.chat([{'role': 'user', 'content': 'hi'}])

    def test_asks_again_without_optional_fields_after_a_400(self):
        seen = []

        def fake(path, payload, timeout=60, provider=None):
            seen.append(payload)
            if 'response_format' in payload or 'reasoning_effort' in payload:
                raise _http_error(400)
            return _answer('```json\n{"a": 1}\n```')

        with _only(AI_API_KEY='AIzaXYZ'), mock.patch.object(ai, 'post_json', side_effect=fake):
            self.assertEqual(json.loads(ai.chat([{'role': 'user', 'content': 'json'}], json_mode=True)), {'a': 1})
        self.assertEqual(len(seen), 2)
        self.assertNotIn('response_format', seen[1])

    def test_empty_answer_moves_on_to_the_next_service(self):
        def fake(path, payload, timeout=60, provider=None):
            return _answer('' if provider['name'] == 'gemini' else 'ok')

        with _only(AI_API_KEY='AIzaXYZ', AI2_API_KEY='gsk_abc'), mock.patch.object(ai, 'post_json', side_effect=fake):
            self.assertEqual(ai.chat([{'role': 'user', 'content': 'hi'}]), 'ok')

    def test_thinking_model_gets_more_room_after_an_empty_answer(self):
        budgets = []

        def fake(path, payload, timeout=60, provider=None):
            budgets.append(payload['max_tokens'])
            return _answer('' if len(budgets) == 1 else 'javob')

        with _only(AI_API_KEY='gsk_abc'), mock.patch.object(ai, 'post_json', side_effect=fake):
            self.assertEqual(ai.chat([{'role': 'user', 'content': 'hi'}], max_tokens=20), 'javob')
        self.assertEqual(len(budgets), 2)
        self.assertGreaterEqual(budgets[1], 1500)
        self.assertGreater(budgets[1], budgets[0])

    def test_a_model_that_is_gone_is_replaced_and_remembered(self):
        used = []

        def fake_post(path, payload, timeout=60, provider=None):
            used.append(payload['model'])
            if payload['model'] == 'old-model':
                raise _http_error(404)
            return _answer('salom')

        models = {'data': [{'id': 'whisper-large'}, {'id': 'some/other-model'}, {'id': 'openai/gpt-oss-120b'}, {'id': 'old-model'}]}
        with _only(AI_API_KEY='gsk_abc', AI_MODEL='old-model'), mock.patch.object(ai, 'post_json', side_effect=fake_post), \
                mock.patch.object(ai, 'get_json', return_value=models) as listed:
            self.assertEqual(ai.chat([{'role': 'user', 'content': 'hi'}]), 'salom')
            self.assertEqual(ai.chat([{'role': 'user', 'content': 'hi'}]), 'salom')
        # the preferred model is tried first, speech models are never tried, and the choice is kept
        self.assertEqual(used, ['old-model', 'openai/gpt-oss-120b', 'openai/gpt-oss-120b'])
        self.assertEqual(listed.call_count, 1)


class RequestHeaderTests(AiTestBase):
    def test_requests_name_their_client_and_carry_the_key(self):
        seen = {}

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return json.dumps(_answer('ok')).encode('utf-8')

        def fake_urlopen(req, timeout=None):
            seen.update({k.lower(): v for k, v in req.header_items()})
            return FakeResponse()

        with _only(AI_API_KEY='gsk_abc'), mock.patch.object(ai.urllib.request, 'urlopen', side_effect=fake_urlopen):
            self.assertEqual(ai.chat([{'role': 'user', 'content': 'hi'}]), 'ok')
        self.assertEqual(seen['user-agent'], ai.USER_AGENT)
        self.assertNotIn('python-urllib', seen['user-agent'].lower())
        self.assertEqual(seen['authorization'], 'Bearer gsk_abc')


class FreeModerationTests(AiTestBase):
    def setUp(self):
        super().setUp()
        self.sync = mock.patch.dict(os.environ, {'AI_REVIEW_SYNC': '1'})
        self.sync.start()
        self.addCleanup(self.sync.stop)

    def test_listing_is_checked_by_the_chat_model_when_the_service_is_not_openai(self):
        chat_answer = '{"flagged": true, "categories": ["harassment", "made-up"]}'
        with _only(AI_API_KEY='gsk_abc', AI_REVIEW_SYNC='1'), mock.patch.object(ai, 'chat', return_value=chat_answer) as chat:
            with mock.patch.object(ai, 'post_json') as pj:
                l = _listing(desc='Yomon matn')
        l.refresh_from_db()
        self.assertEqual(l.ai_review['status'], 'flagged')
        self.assertIn('Haqorat', ' | '.join(l.ai_review['reasons']))
        self.assertNotIn('made-up', ' | '.join(l.ai_review['reasons']))
        self.assertTrue(chat.called)
        self.assertFalse(pj.called)

    def test_clean_listing_stays_ok(self):
        with _only(AI_API_KEY='AIzaXYZ', AI_REVIEW_SYNC='1'), mock.patch.object(ai, 'chat', return_value='{"flagged": false, "categories": []}'):
            l = _listing(desc="Yaxshi kvartira, hamma sharoitlari bor.")
        l.refresh_from_db()
        self.assertEqual(l.ai_review['status'], 'ok')

    def test_a_broken_answer_does_not_flag_or_crash(self):
        with _only(AI_API_KEY='gsk_abc', AI_REVIEW_SYNC='1'), mock.patch.object(ai, 'chat', return_value='not json'):
            l = _listing(desc="Yaxshi kvartira, hamma sharoitlari bor.")
        l.refresh_from_db()
        self.assertEqual(l.ai_review['status'], 'ok')
