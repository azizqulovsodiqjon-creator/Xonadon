import re
import secrets

from django.db import models
from django.utils import timezone


def normalize_phone(raw):
    """
    Collapse any way a phone number might be typed/formatted
    ('+998 90 123 45 67', '998901234567', '901234567', ...) down to one
    canonical 9-digit local form, so the same person always maps to the
    same Profile/username instead of silently forking into a new
    "account" every time they type their number slightly differently.
    """
    digits = re.sub(r'\D', '', str(raw or ''))
    if digits.startswith('998') and len(digits) > 9:
        digits = digits[-9:]
    return digits


# Per-originating-tier lifecycle: an ordered list of (stage, days) the
# listing steps through before it's deleted. TOP started listings never
# pass through VIP, and the final "regular" stage's length depends on
# which tier it started as (paid tiers get a shorter regular tail).
TIER_LIFECYCLE = {
    'vip': [('vip', 10), ('top', 5), ('regular', 2)],
    'top': [('top', 7), ('regular', 5)],
    'regular': [('regular', 7)],
}


class Listing(models.Model):
    DEAL_CHOICES = [
        ('sotuv', 'Sotuv'),
        ('ijara', 'Ijara'),
        ('kunlik', 'Kunlik'),
    ]
    POSTED_TIER_CHOICES = [('regular', 'Oddiy'), ('top', 'Top'), ('vip', 'Vip')]
    CURRENCY_CHOICES = [('ye', "у.е"), ('usd', 'USD'), ('uzs', "UZS (so'm)")]

    title = models.CharField(max_length=255)
    desc = models.TextField(blank=True)
    price = models.CharField(max_length=50)
    currency = models.CharField(max_length=10, choices=CURRENCY_CHOICES, default='ye')
    district = models.CharField(max_length=100)
    lat = models.FloatField()
    lng = models.FloatField()
    rooms = models.IntegerField(null=True, blank=True)
    area = models.IntegerField(default=0)
    floor = models.CharField(max_length=50, blank=True)
    type = models.CharField(max_length=100)
    type_key = models.CharField(max_length=50)
    repair = models.CharField(max_length=100, blank=True)
    condition = models.CharField(max_length=100, blank=True)
    phone = models.CharField(max_length=30, blank=True)
    seller = models.CharField(max_length=100)
    owner_role = models.CharField(max_length=100, default="Uy egasi")
    owner = models.BooleanField(default=True)
    # True for a buyer's "qidiryapman" listing ("Sotib olaman"/"Ijaraga
    # olaman") - a budget range, not a specific property for sale. Same
    # Listing table/shape as a seller's listing (simplest to filter/list
    # together), just with a narrower posting form and `price` holding a
    # "min-max" range string instead of one number - see PRICE_RANGE_SEP
    # in views.py/script.js for how that range is packed/unpacked.
    is_wanted = models.BooleanField(default=False)
    mortgage = models.BooleanField(default=False)
    deal = models.CharField(max_length=20, choices=DEAL_CHOICES, default='sotuv')
    vip = models.BooleanField(default=False)
    top = models.BooleanField(default=False)
    sold = models.BooleanField(default=False)
    views_count = models.PositiveIntegerField(default=0)
    # True once the owner is confirmed against the cadastre (automatically
    # or by an admin) - shown as an 'Egasi tasdiqlangan' badge. The
    # cadastral number itself never leaves the server (see CadastreCheck).
    ownership_verified = models.BooleanField(default=False)
    likes_count = models.PositiveIntegerField(default=0)
    # Which tier this listing was ORIGINALLY posted/paid as - decides which
    # lifecycle (TIER_LIFECYCLE above) it steps down through as it ages.
    posted_tier = models.CharField(max_length=20, choices=POSTED_TIER_CHOICES, default='regular')
    # When the CURRENT stage (vip/top/regular) began - reset every time
    # the listing steps down a stage. Used to compute when it's next due
    # to downgrade or (at the final stage) be deleted.
    stage_started_at = models.DateTimeField(default=timezone.now)
    # Telegram channel message ids (comma-separated) for this listing's post,
    # kept so the post can be deleted when the listing is sold.
    tg_message_ids = models.CharField(max_length=500, blank=True, default='')
    # The listing's auto-posted Instagram copy (see listings/social.py) -
    # also what stops the same listing from being posted twice.
    ig_media_id = models.CharField(max_length=64, blank=True, default='')
    # Machine translations of title/desc into the other site languages -
    # see listings/translate.py for the shape and how it's kept fresh.
    translations = models.JSONField(default=dict, blank=True)
    # Background check of new/edited listings (listings/ai.py): {'status': 'ok'|'flagged'|'cleared',
    # 'reasons': [...], 'checked_at': ..., '_src': hash of the checked text}. Admin-only, never in the API.
    ai_review = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        if self.pk is None:
            # First save: lock in which lifecycle this listing follows,
            # from whatever vip/top flags it was created with.
            self.posted_tier = 'vip' if self.vip else ('top' if self.top else 'regular')
            if not self.stage_started_at:
                self.stage_started_at = timezone.now()
        super().save(*args, **kwargs)

    def current_stage(self):
        if self.vip:
            return 'vip'
        if self.top:
            return 'top'
        return 'regular'

    def __str__(self):
        return self.title


class ListingImage(models.Model):
    # Nullable so a photo can be uploaded (and compressed) BEFORE the
    # listing it belongs to exists - needed for paid tiers, where the
    # real Listing isn't created until Stripe confirms payment, well
    # after the file picker in the browser (and the in-memory File
    # objects) are gone. The uploader gets an id back immediately and
    # the id travels along in the listing payload; whichever code path
    # actually creates the Listing links these rows to it afterward.
    listing = models.ForeignKey(Listing, related_name='images', on_delete=models.CASCADE, null=True, blank=True)
    # Stored as a data: URI (base64) directly in Postgres rather than on
    # local disk - Render's free-tier filesystem is wiped on every
    # deploy/restart, which silently discarded every photo before.
    image = models.TextField()
    # A small copy of the same picture (also a data: URI) for listing cards. Made the first time
    # /photo/<id>-s.jpg is asked for - see views.listing_photo - so older photos need no backfill.
    thumb = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.listing_id or 'unlinked'} - image"


class VoiceNote(models.Model):
    """An optional spoken description recorded in-browser while posting a
    listing. Same pre-upload-then-link pattern as ListingImage (nullable
    listing FK, base64 data: URI in Postgres) for the same reason - paid
    tiers don't create the real Listing until Stripe confirms, well after
    the in-browser recording exists."""
    listing = models.OneToOneField(Listing, related_name='voice_note', on_delete=models.CASCADE, null=True, blank=True)
    audio = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.listing_id or 'unlinked'} - voice note"


class Profile(models.Model):
    # Nullable (not blank='') so Google-signup profiles - which have no
    # phone at all - can coexist without tripping the uniqueness
    # constraint: Postgres/Django allow many NULLs in a unique column,
    # but not many empty strings.
    phone = models.CharField(max_length=30, unique=True, null=True, blank=True)
    email = models.EmailField(unique=True, null=True, blank=True)
    username = models.CharField(max_length=100, blank=True)
    full_name = models.CharField(max_length=150, blank=True)
    role = models.CharField(max_length=100, default="Uy egasi")
    # A random 6-digit "account number" shown to the user and in the
    # admin panel instead of the raw database id (which starts at 1 and
    # would take 100,000+ signups to ever reach 6 digits on its own).
    # Purely cosmetic/lookup - every real relationship still uses the
    # normal `id` PK.
    public_id = models.CharField(max_length=6, unique=True, blank=True)
    balance_cents = models.IntegerField(default=0)  # USD cents, topped up via Stripe
    # Placements left over from a bought TOP/VIP plan: one payment buys a
    # pack (see TIER_PACKS in views.py), the first placement is used at once
    # and the rest wait here until the owner spends them on other listings.
    top_credits = models.IntegerField(default=0)
    vip_credits = models.IntegerField(default=0)
    # True once an admin approves a VerificationRequest for this profile -
    # drives the checkmark shown next to their name across the site.
    verified = models.BooleanField(default=False)
    # Hash of the account's login code, generated at sign-up and shown to
    # the user exactly once. Empty for Google-only profiles and for
    # profiles created before login codes existed.
    login_code_hash = models.CharField(max_length=128, blank=True, default='')
    # The password the user chose at sign-up (Django's make_password format).
    # Replaces the generated login code for new sign-ups; accounts that only
    # have a login code can still log in with that code as their password.
    password_hash = models.CharField(max_length=128, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        # Always store the canonical form so two different-looking phone
        # numbers can never create two separate identities for the same
        # person. Only applies when a phone is actually set - Google-only
        # profiles have none.
        if self.phone:
            self.phone = normalize_phone(self.phone)
        if not self.public_id:
            self.public_id = self._new_public_id()
        super().save(*args, **kwargs)

    @staticmethod
    def _new_public_id():
        import random
        for _ in range(50):  # astronomically unlikely to ever need more than a couple tries
            candidate = str(random.randint(100000, 999999))
            if not Profile.objects.filter(public_id=candidate).exists():
                return candidate
        # 900,000 possible 6-digit ids - only reachable if nearly all of
        # them are already taken, at which point the site has bigger
        # problems than this ever getting hit.
        raise RuntimeError("Could not find an unused 6-digit public_id")

    def __str__(self):
        return self.username or self.phone


class Message(models.Model):
    """
    A single chat message between two users, identified by username (the
    same lightweight, client-asserted identity the rest of the site uses -
    there's no real per-request auth here, matching the existing app).
    """
    listing = models.ForeignKey(Listing, null=True, blank=True, on_delete=models.SET_NULL, related_name='messages')
    sender = models.CharField(max_length=100)
    receiver = models.CharField(max_length=100)
    text = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)
    read = models.BooleanField(default=False)

    class Meta:
        ordering = ['created_at']

    def __str__(self):
        return f"{self.sender} -> {self.receiver}: {self.text[:30]}"


class PendingListingPayment(models.Model):
    """
    A listing "waiting on payment": created right before we redirect the
    user to Stripe Checkout, and turned into a real Listing only once
    Stripe confirms the payment (via the success-redirect confirm call
    and/or the webhook - whichever arrives first; both are idempotent).

    The listing's own price/amount is decided server-side from `tier`,
    never trusted from the client, so nobody can tamper with what they
    actually pay.
    """
    TIER_CHOICES = [('regular', 'Oddiy'), ('top', 'Top'), ('vip', 'Vip')]

    stripe_session_id = models.CharField(max_length=255, unique=True)
    tier = models.CharField(max_length=20, choices=TIER_CHOICES)
    amount_cents = models.IntegerField()
    currency = models.CharField(max_length=10, default='usd')
    payload = models.JSONField()
    paid = models.BooleanField(default=False)
    created_listing = models.ForeignKey(
        Listing, null=True, blank=True, on_delete=models.SET_NULL, related_name='+'
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.tier} payment ({'paid' if self.paid else 'pending'}) - {self.stripe_session_id}"


class PendingBalanceTopup(models.Model):
    """A balance top-up waiting on Stripe confirmation, same idea as
    PendingListingPayment but credits a Profile's balance_cents instead
    of creating a Listing."""

    stripe_session_id = models.CharField(max_length=255, unique=True)
    profile = models.ForeignKey(Profile, on_delete=models.CASCADE, related_name='topups')
    amount_cents = models.IntegerField()
    currency = models.CharField(max_length=10, default='usd')
    paid = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"topup {self.amount_cents}c for {self.profile} ({'paid' if self.paid else 'pending'})"


class UzPayment(models.Model):
    """One Payme/Click payment order. It wraps the same pending rows Stripe
    uses (a PendingListingPayment for a new listing or a tier upgrade, a
    PendingBalanceTopup for a top-up), so once the provider confirms the
    money, finishing it is exactly the Stripe code path. The pending
    row's stripe_session_id holds `session_id` here ("payme-<hex>")."""
    PROVIDER_CHOICES = [('payme', 'Payme'), ('click', 'Click'), ('transfer', "Kartaga o'tkazma")]
    KIND_CHOICES = [('listing', "E'lon / reklama"), ('topup', "Balans to'ldirish")]

    provider = models.CharField(max_length=10, choices=PROVIDER_CHOICES)
    kind = models.CharField(max_length=10, choices=KIND_CHOICES)
    session_id = models.CharField(max_length=64, unique=True)
    pending_listing = models.ForeignKey(PendingListingPayment, null=True, blank=True, on_delete=models.CASCADE, related_name='+')
    pending_topup = models.ForeignKey(PendingBalanceTopup, null=True, blank=True, on_delete=models.CASCADE, related_name='+')
    amount_uzs = models.IntegerField()
    paid = models.BooleanField(default=False)
    paid_at = models.DateTimeField(null=True, blank=True)
    # Click's own ids, kept for support/reconciliation.
    click_trans_id = models.CharField(max_length=64, blank=True, default='')
    click_paydoc_id = models.CharField(max_length=64, blank=True, default='')
    click_cancelled = models.BooleanField(default=False)
    # Manual card transfer: what the payer wrote (name / last 4 digits).
    payer_note = models.CharField(max_length=100, blank=True, default='')
    # Manual card transfer: a photo/screenshot of the bank receipt ("chek")
    # the payer uploads, stored as a data: URI like listing photos. The
    # admin checks it against the bank app before confirming the payment.
    receipt = models.TextField(blank=True, default='')
    receipt_uploaded_at = models.DateTimeField(null=True, blank=True)
    # Set when the admin rejects a card transfer (no money came in / the
    # receipt is fake) - it leaves the admin's queue and is never finished.
    rejected_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.provider} #{self.pk} {self.amount_uzs} so'm ({'paid' if self.paid else 'pending'})"


class PaymeTransaction(models.Model):
    """A Payme Merchant API transaction (CreateTransaction ... Perform /
    Cancel). Kept apart from UzPayment because Payme may cancel one
    transaction and open a new one for the same order, and must still be
    able to look the old one up (CheckTransaction / GetStatement)."""
    STATE_CREATED, STATE_PERFORMED = 1, 2
    STATE_CANCELLED, STATE_CANCELLED_AFTER_PERFORM = -1, -2

    payme_id = models.CharField(max_length=64, unique=True)
    payment = models.ForeignKey(UzPayment, on_delete=models.CASCADE, related_name='payme_transactions')
    payme_time = models.BigIntegerField()      # Payme's own timestamp (ms)
    amount_tiyin = models.BigIntegerField()
    state = models.IntegerField(default=STATE_CREATED)
    reason = models.IntegerField(null=True, blank=True)
    create_time = models.BigIntegerField()     # our timestamps, ms
    perform_time = models.BigIntegerField(default=0)
    cancel_time = models.BigIntegerField(default=0)

    def __str__(self):
        return f"payme {self.payme_id} state={self.state}"


class PaymentEvent(models.Model):
    """One completed payment, for the admin 'qancha pul to'lagan' report.
    Written at each of the 4 places money actually changes hands (balance
    top-up, a new TOP/VIP listing paid by card or balance, a tier upgrade
    paid by card or balance) - see views.py's _record_payment_event().
    Keyed by username (not a Profile FK) because a card-paid listing
    purchase only ever has the username the payload was posted under,
    the same "not a real per-request identity" tradeoff the rest of this
    app already makes (Message, Listing.seller, etc.)."""
    KIND_CHOICES = [
        ('balance_topup', "Balans to'ldirish"),
        ('tier_purchase', "E'lon turi (yangi)"),
        ('tier_upgrade', "Reklama qilish (mavjud e'lon)"),
    ]
    username = models.CharField(max_length=100)
    kind = models.CharField(max_length=20, choices=KIND_CHOICES)
    tier = models.CharField(max_length=20, blank=True)  # 'top'/'vip' when relevant, blank for a plain top-up
    amount_cents = models.IntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.username}: {self.kind} {self.amount_cents}c"


class TierDiscount(models.Model):
    """An admin-granted price break on a profile's NEXT TOP or VIP listing
    purchase - see ListingViewSet-adjacent admin_create_discount() and
    _discounted_price_cents() in views.py. One-time use: `used` flips to
    True the moment it's actually spent (see _finalize_pending_payment/
    create_listing_from_balance), never before, so an abandoned/failed
    checkout doesn't burn it."""
    TIER_CHOICES = [('top', 'Top'), ('vip', 'Vip')]

    profile = models.ForeignKey(Profile, on_delete=models.CASCADE, related_name='discounts')
    tier = models.CharField(max_length=20, choices=TIER_CHOICES)
    percent = models.PositiveIntegerField()
    used = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    used_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"{self.profile.username}: {self.percent}% off {self.tier} ({'used' if self.used else 'active'})"


def _new_telegram_token():
    return secrets.token_urlsafe(16)


class TelegramVerification(models.Model):
    """
    Bridges the site's phone signup flow to Telegram's official Gateway
    API (gatewayapi.telegram.org) in place of SMS: given just a phone
    number, Telegram itself looks up the matching Telegram account and
    delivers the code directly - no bot to start, no contact to share.
    `token` is our own reference the frontend holds onto; it maps to
    Telegram's `gateway_request_id`, which is what's actually used to
    check the code via checkVerificationStatus.

    chat_id/code are unused by this flow (kept only so older rows from
    the previous bot-based implementation still deserialize fine).
    """
    token = models.CharField(max_length=40, unique=True, default=_new_telegram_token)
    phone = models.CharField(max_length=30)
    chat_id = models.CharField(max_length=40, blank=True)
    code = models.CharField(max_length=6, blank=True)
    gateway_request_id = models.CharField(max_length=128, blank=True)
    verified = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"telegram verify {self.phone} ({'verified' if self.verified else 'pending'})"


class SoldListingRecord(models.Model):
    """
    A lightweight snapshot taken right before a sold Listing is deleted.
    Listings now disappear from the site the instant they're marked sold
    (no grace period), so nothing about the sale survives in the Listing
    table itself - this keeps just enough (title/price/seller/district/
    tier) for admin stats to still show sold-listing history/totals.
    """
    title = models.CharField(max_length=255)
    price = models.CharField(max_length=50)
    seller = models.CharField(max_length=100)
    district = models.CharField(max_length=100)
    tier = models.CharField(max_length=20, default='regular')
    original_listing_id = models.IntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"sold: {self.title} ({self.price})"


class VerificationRequest(models.Model):
    """
    One 'tasdiqlash' (verified badge) attempt: the user submits a photo
    of their ID and a selfie holding it, an admin reviews the two images
    in the admin panel and approves or rejects. Approving flips
    Profile.verified, which is what actually drives the checkmark shown
    next to their name everywhere. Images stored as data: URIs, same
    reasoning as ListingImage - Render's disk is wiped every deploy.
    """
    STATUS_CHOICES = [('pending', 'Kutilmoqda'), ('approved', 'Tasdiqlangan'), ('rejected', 'Rad etilgan')]

    profile = models.ForeignKey(Profile, on_delete=models.CASCADE, related_name='verification_requests')
    id_photo = models.TextField()
    selfie_photo = models.TextField()
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    created_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"verification for {self.profile} ({self.status})"


class Visitor(models.Model):
    """One browser that opened the site, registered or not - counted for
    the admin's "Tashriflar" view, never shown in the profiles list. The
    id is a random token the browser keeps in localStorage; `username`
    is filled in once that browser is signed in (else it's a guest)."""
    visitor_id = models.CharField(max_length=40, unique=True)
    username = models.CharField(max_length=100, blank=True, default='')
    device = models.CharField(max_length=20, blank=True, default='')
    referrer = models.CharField(max_length=200, blank=True, default='')
    page_views = models.IntegerField(default=0)
    first_seen = models.DateTimeField(auto_now_add=True)
    last_seen = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.username or f'mehmon {self.visitor_id[:6]}'


class VisitDay(models.Model):
    """Which day(s) a visitor came - for "bugun / shu hafta / shu oy"
    unique-visitor counts."""
    visitor = models.ForeignKey(Visitor, on_delete=models.CASCADE, related_name='days')
    date = models.DateField()

    class Meta:
        unique_together = [('visitor', 'date')]


class SiteSetting(models.Model):
    """Tiny key/value store for values the app must update on its own at
    runtime and keep across restarts/deploys - e.g. the Instagram access
    token, which has to be refreshed before it expires every 60 days (an
    env var can't be rewritten from inside the app)."""
    key = models.CharField(max_length=100, unique=True)
    value = models.TextField(blank=True, default='')
    updated_at = models.DateTimeField(auto_now=True)

    @classmethod
    def get(cls, key, default=''):
        row = cls.objects.filter(key=key).first()
        return row.value if row else default

    @classmethod
    def put(cls, key, value):
        cls.objects.update_or_create(key=key, defaults={'value': value})

    def __str__(self):
        return self.key


class Like(models.Model):
    """One (listing, username) like - unique together so the same person
    can't like the same listing twice, and so we can list 'my liked
    listings' reliably from the server (not just a local toggle that
    resets on reload/relogin)."""
    listing = models.ForeignKey(Listing, on_delete=models.CASCADE, related_name='likes')
    username = models.CharField(max_length=100)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('listing', 'username')

    def __str__(self):
        return f"{self.username} likes {self.listing_id}"

class CadastreCheck(models.Model):
    """
    The owner's cadastral number for a listing, kept private: it is never
    part of any public API response. If the cadastre data matches the
    poster's name the listing is approved automatically; otherwise the
    check waits in the admin panel (`reason` says why) for a manual call.
    """
    STATUS_CHOICES = [('pending', 'Kutilmoqda'), ('approved', 'Tasdiqlangan'), ('rejected', 'Rad etilgan')]

    listing = models.OneToOneField(Listing, related_name='cadastre_check', on_delete=models.CASCADE)
    cadastre_number = models.CharField(max_length=40, db_index=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    reason = models.CharField(max_length=200, blank=True)
    found_owner = models.CharField(max_length=200, blank=True)
    found_address = models.CharField(max_length=300, blank=True)
    found_area = models.FloatField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"cadastre {self.cadastre_number} ({self.status})"


class ImportSource(models.Model):
    """A public place the importer (listings/importer.py) reads housing ads
    from - for now a public Telegram channel, by its @handle."""
    KIND_CHOICES = [('telegram', 'Telegram kanal')]

    kind = models.CharField(max_length=20, choices=KIND_CHOICES, default='telegram')
    handle = models.CharField(max_length=64, unique=True)
    title = models.CharField(max_length=200, blank=True, default='')
    active = models.BooleanField(default=True)
    # Newest post id already looked at - older ones are not read again.
    last_post_id = models.BigIntegerField(default=0)
    last_run_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=300, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f'{self.kind}:{self.handle}'


class ImportedPost(models.Model):
    """One post the importer has looked at, and what became of it:
    published as a listing by itself (everything needed was found), waiting
    for the admin (`reasons` says what is missing), or skipped."""
    STATUS_CHOICES = [
        ('published', "Saytga chiqdi"), ('review', 'Admin kutilmoqda'), ('rejected', 'Rad etilgan'),
        ('skipped', "E'lon emas"), ('duplicate', 'Takror'), ('expired', "Muddati o'tdi"),
    ]

    source = models.ForeignKey(ImportSource, on_delete=models.CASCADE, related_name='posts')
    external_id = models.CharField(max_length=64)
    url = models.CharField(max_length=300, blank=True, default='')
    text = models.TextField(blank=True, default='')
    posted_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='skipped', db_index=True)
    # What is missing or doubtful, in words the admin reads.
    reasons = models.JSONField(default=list, blank=True)
    # The listing fields worked out from the post (and ids of its saved photos).
    data = models.JSONField(default=dict, blank=True)
    # Same phone + price + kind of property = the same ad posted again.
    fingerprint = models.CharField(max_length=40, blank=True, default='', db_index=True)
    listing = models.ForeignKey(Listing, null=True, blank=True, on_delete=models.SET_NULL, related_name='imported_from')
    published_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('source', 'external_id')

    def __str__(self):
        return f'{self.source.handle}/{self.external_id} ({self.status})'
