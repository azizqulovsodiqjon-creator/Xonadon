import base64
import io
import json

from django.test import TestCase
from PIL import Image

from . import views
from .models import Listing, ListingImage


def _data_uri(size=(1200, 900)):
    buf = io.BytesIO()
    Image.effect_noise(size, 60).convert('RGB').save(buf, 'JPEG', quality=80)     # noise: a file of real-photo weight
    return 'data:image/jpeg;base64,' + base64.b64encode(buf.getvalue()).decode('ascii')


def _listing(**kw):
    fields = dict(title='Olmazor Cityda 2 xonali kvartira ijaraga beriladi', desc='Kvartira 3-qavatda joylashgan.\n\nManba: Telegram.',
                  price='2500000', currency='uzs', district='Jizzax shahri', lat=40.12, lng=67.84, rooms=2, area=54,
                  type='Kvartira', type_key='kvartira', seller='egasi', phone='+998901234567', deal='ijara')
    fields.update(kw)
    return Listing.objects.create(**fields)


class PhotoDeliveryTests(TestCase):
    def setUp(self):
        self.listing = _listing()
        self.photo = ListingImage.objects.create(listing=self.listing, image=_data_uri())

    def test_listings_answer_carries_addresses_not_pictures(self):
        response = self.client.get('/api/listings/')
        row = response.json()[0]
        self.assertEqual(row['images'], [{'id': self.photo.id, 'image': f'/photo/{self.photo.id}.jpg',
                                          'thumb': f'/photo/{self.photo.id}-s.jpg'}])
        self.assertLess(len(response.content), 3000)
        self.assertNotIn(b'base64', response.content)

    def test_listings_answer_does_not_read_the_pictures_from_the_database(self):
        ListingImage.objects.create(listing=_listing(title='Ikkinchi kvartira sotiladi', deal='sotuv'), image=_data_uri())
        with self.assertNumQueries(4) as ctx:       # a setting, the expiry sweep, the listings, their photo ids
            self.client.get('/api/listings/')
        self.assertFalse(any('"image"' in q['sql'] for q in ctx.captured_queries))

    def test_photo_is_served_as_a_file_the_browser_may_keep(self):
        response = self.client.get(f'/photo/{self.photo.id}.jpg')
        self.assertEqual((response.status_code, response['Content-Type']), (200, 'image/jpeg'))
        self.assertIn('immutable', response['Cache-Control'])
        self.assertEqual(Image.open(io.BytesIO(response.content)).size, (1200, 900))

    def test_small_copy_is_made_once_and_kept(self):
        full = len(self.client.get(f'/photo/{self.photo.id}.jpg').content)
        small = self.client.get(f'/photo/{self.photo.id}-s.jpg')
        self.assertEqual(small.status_code, 200)
        self.assertEqual(max(Image.open(io.BytesIO(small.content)).size), 640)
        self.assertLess(len(small.content), full / 2)
        self.photo.refresh_from_db()
        self.assertTrue(self.photo.thumb.startswith('data:image/jpeg;base64,'))
        with self.assertNumQueries(1):              # the second time it is only read
            again = self.client.get(f'/photo/{self.photo.id}-s.jpg')
        self.assertEqual(again.content, small.content)

    def test_photo_not_tied_to_a_listing_is_not_served(self):
        loose = ListingImage.objects.create(listing=None, image=_data_uri((300, 300)))
        self.assertEqual(self.client.get(f'/photo/{loose.id}.jpg').status_code, 404)
        self.assertEqual(self.client.get(f'/photo/{loose.id}-s.jpg').status_code, 404)
        self.assertEqual(self.client.get('/photo/999999.jpg').status_code, 404)


class SearchPageTests(TestCase):
    def setUp(self):
        self.rent = _listing()
        self.sale = _listing(title='Zargarlikda hovli sotiladi', deal='sotuv', type='Hovli/dacha', type_key='hovli', price='85000', currency='ye')
        self.photo = ListingImage.objects.create(listing=self.rent, image=_data_uri((400, 300)))

    def test_category_page_has_its_own_title_heading_address_and_links(self):
        html = self.client.get('/jizzax/kvartira-ijara').content.decode('utf-8')
        self.assertIn('<title>Jizzaxda kvartira ijaraga', html)
        self.assertIn('<h1 class="results-title">Jizzaxda kvartira ijaraga</h1>', html)
        self.assertIn('/jizzax/kvartira-ijara">', html)                       # canonical
        self.assertIn('data-seo-deal="ijara" data-seo-type="kvartira"', html)
        self.assertIn(f'<a href="/elon/{self.rent.id}">', html)
        self.assertNotIn(f'<a href="/elon/{self.sale.id}">', html)            # a house for sale is not a flat to rent
        self.assertIn("Hozir 1 ta e", html)
        self.assertIn('"@type": "ItemList"', html)

    def test_unknown_category_is_the_home_page(self):
        response = self.client.get('/jizzax/boshqa-narsa')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('data-seo-deal', response.content.decode('utf-8'))

    def test_home_page_links_to_every_listing_and_to_the_categories(self):
        html = self.client.get('/').content.decode('utf-8')
        for listing in (self.rent, self.sale):
            self.assertIn(f'<a href="/elon/{listing.id}">', html)
        self.assertIn('href="/jizzax/hovli-sotiladi"', html)

    def test_every_category_page_is_linked_from_the_home_page(self):
        # The footer no longer lists the categories: the five kinds under the search field link to
        # theirs, and the plain list for crawlers carries all of them.
        html = self.client.get('/').content.decode('utf-8')
        for slug in views.SEO_PAGES:
            self.assertIn(f'href="/jizzax/{slug}"', html, slug)
        footer = html.split('<footer class="site-footer">')[1].split('</footer>')[0]
        self.assertNotIn('/jizzax/', footer)
        # the controls the scripts look up by id are each on the page exactly once
        for element_id in ('segment', 'typeDropdown', 'filterPillsRow', 'filtersBtn', 'mapBtn', 'searchInput',
                           'postAdBtn', 'vipScroll', 'regularGrid'):
            self.assertEqual(html.count(f'id="{element_id}"'), 1, element_id)

    def test_listing_page_describes_the_listing_to_a_crawler(self):
        html = self.client.get(f'/elon/{self.rent.id}').content.decode('utf-8')
        self.assertIn('<h1>Olmazor Cityda 2 xonali kvartira ijaraga beriladi</h1>', html)
        self.assertIn('Kvartira 3-qavatda joylashgan.', html)
        block = html.split('<script type="application/ld+json">')[-1].split('</script>')[0]
        data = json.loads(block)
        self.assertEqual(data['@type'], 'RealEstateListing')
        self.assertEqual((data['offers']['price'], data['offers']['priceCurrency']), (2500000, 'UZS'))
        self.assertEqual(data['about']['numberOfRooms'], 2)
        self.assertTrue(data['image'][0].endswith(f'/photo/{self.photo.id}.jpg'))
        self.assertNotIn('Manba', data['description'])

    def test_text_of_a_listing_cannot_break_out_of_the_structured_data(self):
        nasty = _listing(title='Kvartira </script><script>alert(1)</script> sotiladi', deal='sotuv')
        html = self.client.get(f'/elon/{nasty.id}').content.decode('utf-8')
        self.assertNotIn('<script>alert(1)</script>', html)

    def test_sitemap_lists_categories_that_have_listings(self):
        xml = self.client.get('/sitemap.xml').content.decode('utf-8')
        self.assertIn('/jizzax/kvartira-ijara</loc>', xml)
        self.assertIn('/jizzax/hovli-sotiladi</loc>', xml)
        self.assertNotIn('/jizzax/yer-sotiladi</loc>', xml)
        self.assertIn(f'/elon/{self.rent.id}</loc>', xml)
