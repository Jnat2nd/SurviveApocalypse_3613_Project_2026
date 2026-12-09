"""Seed admin, students, landlords, and demo listings."""

from __future__ import annotations

import logging
import re
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, select

from app.database import drop_all, engine, ensure_db_and_tables
from app.models.listing import Listing
from app.models.user import User
from app.services import storage
from app.services.lifecycle import fields_for_status, visible_to_students
from app.utilities.security import encrypt_password

logger = logging.getLogger(__name__)

EXISTING_USERS = [
    ("admin", "admin@example.com", "admin-dev", "admin", "Campus Admin", None, 0),
    (
        "student",
        "student@example.com",
        "stud-dev",
        "student",
        "Registered Student",
        "202012345",
        0,
    ),
    (
        "incoming",
        "incoming@example.com",
        "stud-dev",
        "student",
        "Provisional Incoming",
        None,
        1,
    ),
    ("landlord", "landlord@example.com", "land-dev", "landlord", "Landlord One", None, 0),
    (
        "landlord2",
        "landlord2@example.com",
        "land-dev",
        "landlord",
        "Landlord Two",
        None,
        0,
    ),
]

ADDITIONAL_STUDENTS = [
    ("amara.johnson", "amara.johnson@example.com", "stud-dev", "student", "Amara Johnson", "202100101", 0),
    ("liam.chen", "liam.chen@example.com", "stud-dev", "student", "Liam Chen", "202100102", 0),
    ("maya.patel", "maya.patel@example.com", "stud-dev", "student", "Maya Patel", "202100103", 0),
    ("noah.williams", "noah.williams@example.com", "stud-dev", "student", "Noah Williams", "202100104", 0),
    ("sophia.martinez", "sophia.martinez@example.com", "stud-dev", "student", "Sophia Martinez", "202100105", 0),
    ("ethan.brown", "ethan.brown@example.com", "stud-dev", "student", "Ethan Brown", "202100106", 0),
    ("aisha.rahman", "aisha.rahman@example.com", "stud-dev", "student", "Aisha Rahman", "202100107", 0),
    ("lucas.garcia", "lucas.garcia@example.com", "stud-dev", "student", "Lucas Garcia", "202100108", 0),
    ("grace.okafor", "grace.okafor@example.com", "stud-dev", "student", "Grace Okafor", "202100109", 0),
    ("oliver.nguyen", "oliver.nguyen@example.com", "stud-dev", "student", "Oliver Nguyen", "202100110", 0),
    ("emilia.smith", "emilia.smith@example.com", "stud-dev", "student", "Emilia Smith", "202100111", 0),
    ("harper.lee", "harper.lee@example.com", "stud-dev", "student", "Harper Lee", "202100112", 0),
    ("benjamin.clarke", "benjamin.clarke@example.com", "stud-dev", "student", "Benjamin Clarke", "202100113", 0),
    ("zoe.thompson", "zoe.thompson@example.com", "stud-dev", "student", "Zoe Thompson", "202100114", 0),
    ("aiden.kim", "aiden.kim@example.com", "stud-dev", "student", "Aiden Kim", "202100115", 0),
    ("isla.murphy", "isla.murphy@example.com", "stud-dev", "student", "Isla Murphy", None, 1),
    ("ravi.desai", "ravi.desai@example.com", "stud-dev", "student", "Ravi Desai", None, 1),
    ("elena.petrov", "elena.petrov@example.com", "stud-dev", "student", "Elena Petrov", None, 1),
]

ADDITIONAL_LANDLORDS = [
    ("chen.properties", "owner@chenproperties.example.com", "land-dev", "landlord", "Mei Chen", None, 0),
    ("harbor.rentals", "owner@harborrentals.example.com", "land-dev", "landlord", "Daniel Harbor", None, 0),
    ("oakwood.estates", "owner@oakwoodestates.example.com", "land-dev", "landlord", "Priya Shah", None, 0),
    ("riverside.homes", "owner@riversidehomes.example.com", "land-dev", "landlord", "Marcus Rivera", None, 0),
    ("campus.keepers", "owner@campuskeepers.example.com", "land-dev", "landlord", "Hannah Brooks", None, 0),
    ("sunrise.leases", "owner@sunriseleases.example.com", "land-dev", "landlord", "Omar Haddad", None, 0),
    ("greenview.rentals", "owner@greenviewrentals.example.com", "land-dev", "landlord", "Sofia Green", None, 0),
    ("westfield.properties", "owner@westfieldproperties.example.com", "land-dev", "landlord", "James West", None, 0),
    ("maple.housing", "owner@maplehousing.example.com", "land-dev", "landlord", "Amina Yusuf", None, 0),
    ("summit.realty", "owner@summitrealty.example.com", "land-dev", "landlord", "Ethan Summit", None, 0),
    ("brighton.estates", "owner@brightonestates.example.com", "land-dev", "landlord", "Chloe Bright", None, 0),
    ("northgate.rentals", "owner@northgaterentals.example.com", "land-dev", "landlord", "Noah North", None, 0),
    ("stonebridge.homes", "owner@stonebridgehomes.example.com", "land-dev", "landlord", "Leila Stone", None, 0),
]

USERS = [*EXISTING_USERS, *ADDITIONAL_STUDENTS, *ADDITIONAL_LANDLORDS]

EXISTING_LISTINGS = [
    (
        "landlord@example.com", "Verified Active Flat", "st_augustine", 3500,
        "wifi,parking", "active", "555-0100", "photo1.jpg", "2099-01-01T10:00:00+00:00",
    ),
    (
        "landlord@example.com", "Pending Unit", "mount_hope", 2800,
        "wifi", "pending", "555-0101", "", "2099-01-02T10:00:00+00:00",
    ),
]

ADDITIONAL_LISTINGS = [
    (
        "landlord2@example.com", "Mount Hope Studio", "mount_hope", 2150,
        "wifi,laundry", "pending", "555-0103", "", "2099-03-01T10:00:00+00:00",
    ),
    (
        "landlord2@example.com", "Garden Flat", "st_augustine", 2900,
        "wifi,parking,balcony", "approved", "555-0104", "photo4.jpg", "2099-03-02T10:00:00+00:00",
    ),
    (
        "owner@chenproperties.example.com", "Campus View Room", "st_augustine", 1850,
        "wifi,desk", "active", "555-0105", "", "2099-03-03T10:00:00+00:00",
    ),
    (
        "owner@chenproperties.example.com", "Quiet Corner Unit", "mount_hope", 2400,
        "wifi,parking", "inactive", "555-0106", "", "2099-03-04T10:00:00+00:00",
    ),
    (
        "owner@harborrentals.example.com", "Harbor Lane Flat", "mount_hope", 3200,
        "wifi,dishwasher,balcony", "active", "555-0107", "photo7.jpg", "2099-03-05T10:00:00+00:00",
    ),
    (
        "owner@harborrentals.example.com", "Harbor Studio", "st_augustine", 2600,
        "wifi,laundry", "rejected", "555-0108", "", "2099-03-06T10:00:00+00:00",
    ),
    (
        "owner@oakwoodestates.example.com", "Oakwood Shared House", "st_augustine", 1950,
        "wifi,laundry,backyard", "active", "555-0109", "", "2099-03-07T10:00:00+00:00",
    ),
    (
        "owner@oakwoodestates.example.com", "Oakwood Loft", "mount_hope", 3450,
        "wifi,parking,gym", "approved", "555-0110", "photo10.jpg", "2099-03-08T10:00:00+00:00",
    ),
    (
        "owner@riversidehomes.example.com", "Riverside One Bedroom", "mount_hope", 3100,
        "wifi,river-view", "active", "555-0111", "", "2099-04-01T10:00:00+00:00",
    ),
    (
        "owner@riversidehomes.example.com", "Riverside Basement Suite", "st_augustine", 1750,
        "wifi,storage", "pending", "555-0112", "", "2099-04-02T10:00:00+00:00",
    ),
    (
        "owner@campuskeepers.example.com", "Keepers Campus Flat", "st_augustine", 2750,
        "wifi,parking", "active", "555-0113", "", "2099-04-03T10:00:00+00:00",
    ),
    (
        "owner@campuskeepers.example.com", "Keepers Annex", "mount_hope", 2250,
        "wifi,laundry", "inactive", "555-0114", "", "2099-04-04T10:00:00+00:00",
    ),
    (
        "owner@sunriseleases.example.com", "Sunrise Studio", "st_augustine", 2050,
        "wifi,bike-storage", "approved", "555-0115", "", "2099-04-05T10:00:00+00:00",
    ),
    (
        "owner@sunriseleases.example.com", "Sunrise Two Bedroom", "mount_hope", 3600,
        "wifi,parking,laundry", "active", "555-0116", "photo16.jpg", "2099-04-06T10:00:00+00:00",
    ),
    (
        "owner@greenviewrentals.example.com", "Greenview Townhouse", "mount_hope", 3800,
        "wifi,garden,parking", "approved", "555-0117", "", "2099-05-01T10:00:00+00:00",
    ),
    (
        "owner@greenviewrentals.example.com", "Greenview Small Room", "st_augustine", 1600,
        "wifi,desk", "rejected", "555-0118", "", "2099-05-02T10:00:00+00:00",
    ),
    (
        "owner@westfieldproperties.example.com", "Westfield Duplex", "st_augustine", 3300,
        "wifi,parking,dishwasher", "active", "555-0119", "photo19.jpg", "2099-05-03T10:00:00+00:00",
    ),
    (
        "owner@westfieldproperties.example.com", "Westfield Attic Room", "mount_hope", 1700,
        "wifi,storage", "pending", "555-0120", "", "2099-05-04T10:00:00+00:00",
    ),
    (
        "owner@maplehousing.example.com", "Maple Court Flat", "st_augustine", 2850,
        "wifi,laundry,parking", "inactive", "555-0121", "", "2099-06-01T10:00:00+00:00",
    ),
    (
        "owner@maplehousing.example.com", "Maple Studio", "mount_hope", 2350,
        "wifi,desk", "inactive", "555-0122", "", "2099-06-02T10:00:00+00:00",
    ),
    (
        "owner@summitrealty.example.com", "Summit Hill Apartment", "mount_hope", 4100,
        "wifi,gym,parking,balcony", "active", "555-0123", "photo23.jpg", "2099-06-03T10:00:00+00:00",
    ),
    (
        "owner@summitrealty.example.com", "Summit Budget Room", "st_augustine", 1800,
        "wifi,shared-kitchen", "rejected", "555-0124", "", "2099-06-04T10:00:00+00:00",
    ),
    (
        "owner@brightonestates.example.com", "Brighton House Room", "st_augustine", 2300,
        "wifi,laundry,backyard", "pending", "555-0125", "", "2099-07-01T10:00:00+00:00",
    ),
    (
        "owner@brightonestates.example.com", "Brighton Loft", "mount_hope", 3500,
        "wifi,parking,balcony", "inactive", "555-0126", "", "2099-07-02T10:00:00+00:00",
    ),
    (
        "owner@northgaterentals.example.com", "Northgate Family Flat", "mount_hope", 3950,
        "wifi,parking,laundry,garden", "active", "555-0127", "photo27.jpg", "2099-07-03T10:00:00+00:00",
    ),
    (
        "owner@northgaterentals.example.com", "Northgate Studio", "st_augustine", 2200,
        "wifi,desk", "pending", "555-0128", "", "2099-07-04T10:00:00+00:00",
    ),
    (
        "owner@stonebridgehomes.example.com", "Stonebridge Ensuite", "st_augustine", 2650,
        "wifi,ensuite,laundry", "approved", "555-0129", "", "2099-07-05T10:00:00+00:00",
    ),
    (
        "owner@stonebridgehomes.example.com", "Stonebridge Garden Flat", "mount_hope", 3050,
        "wifi,parking,garden", "rejected", "555-0130", "", "2099-07-06T10:00:00+00:00",
    ),
]

LISTINGS = [*EXISTING_LISTINGS, *ADDITIONAL_LISTINGS]

_SEEDED_LISTING_ADDRESSES = {
    ("landlord@example.com", "Verified Active Flat"): "101 Example Palm Way, St. Augustine",
    ("landlord2@example.com", "Garden Flat"): "102 Sample Cocoa Avenue, St. Augustine",
    ("owner@chenproperties.example.com", "Campus View Room"): "103 Demo Hibiscus Lane, St. Augustine",
    ("owner@chenproperties.example.com", "Quiet Corner Unit"): "104 Placeholder Cedar Walk, Mount Hope",
    ("owner@harborrentals.example.com", "Harbor Lane Flat"): "105 Example Orchid Crescent, Mount Hope",
    ("owner@oakwoodestates.example.com", "Oakwood Shared House"): "106 Demo Tamarind Street, St. Augustine",
    ("owner@oakwoodestates.example.com", "Oakwood Loft"): "107 Sample Poui Court, Mount Hope",
    ("owner@riversidehomes.example.com", "Riverside One Bedroom"): "108 Example Jasmine Walk, Mount Hope",
    ("owner@campuskeepers.example.com", "Keepers Campus Flat"): "109 Placeholder Mango Road, St. Augustine",
    ("owner@campuskeepers.example.com", "Keepers Annex"): "110 Demo Silk Cotton Lane, Mount Hope",
    ("owner@sunriseleases.example.com", "Sunrise Studio"): "111 Example Ixora Drive, St. Augustine",
    ("owner@sunriseleases.example.com", "Sunrise Two Bedroom"): "112 Sample Guava Avenue, Mount Hope",
    ("landlord2@example.com", "Mount Hope Studio"): "121 Example Tamarind Place, Mount Hope",
    ("owner@riversidehomes.example.com", "Riverside Basement Suite"): "122 Demo Chaconia Walk, St. Augustine",
    ("owner@westfieldproperties.example.com", "Westfield Attic Room"): "123 Sample Guava Court, Mount Hope",
    ("owner@greenviewrentals.example.com", "Greenview Townhouse"): "113 Demo Chaconia Road, Mount Hope",
    ("owner@westfieldproperties.example.com", "Westfield Duplex"): "114 Placeholder Silk Cotton Avenue, St. Augustine",
    ("owner@maplehousing.example.com", "Maple Court Flat"): "115 Example Mountain Ash Close, St. Augustine",
    ("owner@maplehousing.example.com", "Maple Studio"): "116 Demo Cocoa Lane, Mount Hope",
    ("owner@summitrealty.example.com", "Summit Hill Apartment"): "117 Sample Poui Way, Mount Hope",
    ("owner@brightonestates.example.com", "Brighton Loft"): "118 Placeholder Hibiscus Road, Mount Hope",
    ("owner@northgaterentals.example.com", "Northgate Family Flat"): "119 Demo Cedar Crescent, Mount Hope",
    ("owner@stonebridgehomes.example.com", "Stonebridge Ensuite"): "120 Example Orchid Walk, St. Augustine",
}
_SEEDED_LISTING_DESCRIPTIONS = {
    ("landlord@example.com", "Verified Active Flat"): "A student-friendly St. Augustine flat with Wi-Fi and parking, suited to everyday campus-area living.",
    ("landlord2@example.com", "Garden Flat"): "A practical St. Augustine flat with Wi-Fi, parking and a balcony for comfortable day-to-day living.",
    ("owner@chenproperties.example.com", "Campus View Room"): "A compact St. Augustine room with a desk and Wi-Fi, set up for study and daily routines.",
    ("owner@chenproperties.example.com", "Quiet Corner Unit"): "A Mount Hope unit with Wi-Fi and parking, offering a simple layout for independent living.",
    ("owner@harborrentals.example.com", "Harbor Lane Flat"): "A Mount Hope flat with Wi-Fi, a dishwasher and a balcony for convenient everyday living.",
    ("owner@oakwoodestates.example.com", "Oakwood Shared House"): "A St. Augustine shared house with Wi-Fi, laundry and backyard access for communal living.",
    ("owner@oakwoodestates.example.com", "Oakwood Loft"): "A Mount Hope loft with Wi-Fi, parking and gym access, arranged for comfortable everyday living.",
    ("owner@riversidehomes.example.com", "Riverside One Bedroom"): "A one-bedroom Mount Hope home with Wi-Fi and river views in a quiet residential setting.",
    ("owner@campuskeepers.example.com", "Keepers Campus Flat"): "A St. Augustine flat with Wi-Fi and parking, providing a straightforward home base for work or study.",
    ("owner@campuskeepers.example.com", "Keepers Annex"): "A Mount Hope unit with Wi-Fi and laundry access, suited to simple independent living.",
    ("owner@sunriseleases.example.com", "Sunrise Studio"): "A St. Augustine studio with Wi-Fi and bike storage, offering a compact setup for daily routines.",
    ("owner@sunriseleases.example.com", "Sunrise Two Bedroom"): "A two-bedroom Mount Hope home with Wi-Fi, parking and laundry, with room to share or spread out.",
    ("landlord2@example.com", "Mount Hope Studio"): "A Mount Hope studio with Wi-Fi and laundry access, offering a compact setup for everyday routines.",
    ("owner@riversidehomes.example.com", "Riverside Basement Suite"): "A St. Augustine basement suite with Wi-Fi and storage, offering a compact home base for everyday living.",
    ("owner@westfieldproperties.example.com", "Westfield Attic Room"): "A Mount Hope attic room with Wi-Fi and storage, using a simple layout for study and daily life.",
    ("owner@greenviewrentals.example.com", "Greenview Townhouse"): "A Mount Hope townhouse with Wi-Fi, a garden and parking, with useful outdoor space.",
    ("owner@westfieldproperties.example.com", "Westfield Duplex"): "A St. Augustine duplex with Wi-Fi, parking and a dishwasher for comfortable everyday living.",
    ("owner@maplehousing.example.com", "Maple Court Flat"): "A St. Augustine flat with Wi-Fi, laundry and parking, bringing practical essentials together.",
    ("owner@maplehousing.example.com", "Maple Studio"): "A Mount Hope studio with Wi-Fi and a desk, creating a compact space for study and daily life.",
    ("owner@summitrealty.example.com", "Summit Hill Apartment"): "A Mount Hope apartment with Wi-Fi, parking, gym access and a balcony for a well-equipped stay.",
    ("owner@brightonestates.example.com", "Brighton Loft"): "A Mount Hope loft with Wi-Fi, parking and a balcony, providing a flexible everyday living space.",
    ("owner@northgaterentals.example.com", "Northgate Family Flat"): "A Mount Hope family flat with Wi-Fi, parking, laundry and garden access for shared routines.",
    ("owner@stonebridgehomes.example.com", "Stonebridge Ensuite"): "A St. Augustine ensuite listing with Wi-Fi and laundry, including a private bathroom.",
}

_SEEDED_LISTING_PHOTO_DIRECTORY = (
    Path(__file__).resolve().parent / "static" / "img" / "listings" / "seeded"
)
_SEEDED_LISTING_PHOTO_PREFIX = "listings/seeded/"
_SEEDED_LISTING_PHOTO_COUNT = 3
_SEEDED_LISTING_IDENTITIES = {
    (owner_email, title) for owner_email, title, *_ in LISTINGS
}
_SEEDED_PENDING_LISTINGS_WITH_PHOTOS = {
    ("landlord2@example.com", "Mount Hope Studio"),
    ("owner@riversidehomes.example.com", "Riverside Basement Suite"),
    ("owner@westfieldproperties.example.com", "Westfield Attic Room"),
}
_PENDING_LISTING_STATUSES = {"pending", "pending_review"}
_SEEDED_PLACEHOLDER_PHOTOS = {
    photos
    for *_, photos, _ in LISTINGS
    if photos and photos.startswith("photo") and photos.endswith(".jpg")
}


_SEEDED_AVATAR_DIRECTORY = (
    Path(__file__).resolve().parent / "static" / "img" / "avatars" / "seeded"
)


def _seed_profile_picture(username: str) -> str:
    key = f"avatars/seeded/{username}.webp"
    asset_path = _SEEDED_AVATAR_DIRECTORY / f"{username}.webp"
    if not asset_path.is_file():
        raise FileNotFoundError(f"Missing seeded avatar asset: {asset_path}")

    public_storage = storage.get_public_storage()
    if not public_storage.exists(key):
        public_storage.put(
            key,
            asset_path.read_bytes(),
            "image/webp",
            storage.PUBLIC_CACHE_CONTROL,
        )
    return key


def _seed_listing_photos(title: str) -> tuple[str, ...]:
    slug = re.sub(r"[^a-z0-9]+", "-", title.casefold()).strip("-")
    filenames = tuple(
        f"{slug}-{index:02}.webp"
        for index in range(1, _SEEDED_LISTING_PHOTO_COUNT + 1)
    )
    keys = tuple(f"{_SEEDED_LISTING_PHOTO_PREFIX}{filename}" for filename in filenames)
    public_storage = storage.get_public_storage()
    for filename, key in zip(filenames, keys, strict=True):
        asset_path = _SEEDED_LISTING_PHOTO_DIRECTORY / filename
        if not asset_path.is_file():
            raise FileNotFoundError(f"Missing seeded listing photo: {asset_path}")
        if not public_storage.exists(key):
            public_storage.put(
                key,
                asset_path.read_bytes(),
                "image/webp",
                storage.PUBLIC_CACHE_CONTROL,
            )
    return keys


def _backfill_seeded_listing_addresses(session: Session) -> bool:
    seeded_emails = {owner_email for owner_email, _ in _SEEDED_LISTING_ADDRESSES}
    seeded_listings = session.exec(
        select(Listing).where(Listing.contact_email.in_(seeded_emails))
    ).all()
    updated = False
    for listing in seeded_listings:
        address = _SEEDED_LISTING_ADDRESSES.get(
            (listing.contact_email, listing.title)
        )
        if address and not listing.address.strip():
            listing.address = address
            session.add(listing)
            updated = True
    return updated


def _backfill_seeded_listing_descriptions(session: Session) -> bool:
    seeded_emails = {owner_email for owner_email, _ in _SEEDED_LISTING_DESCRIPTIONS}
    seeded_listings = session.exec(
        select(Listing).where(Listing.contact_email.in_(seeded_emails))
    ).all()
    updated = False
    for listing in seeded_listings:
        description = _SEEDED_LISTING_DESCRIPTIONS.get(
            (listing.contact_email, listing.title)
        )
        if description and not listing.description.strip():
            listing.description = description
            session.add(listing)
            updated = True
    return updated


def _backfill_seeded_listing_photos(session: Session) -> bool:
    seeded_emails = {owner_email for owner_email, _ in _SEEDED_LISTING_IDENTITIES}
    seeded_listings = session.exec(
        select(Listing).where(Listing.contact_email.in_(seeded_emails))
    ).all()
    seeded_listings_with_photos = [
        listing
        for listing in seeded_listings
        if (
            (listing.contact_email, listing.title) in _SEEDED_LISTING_IDENTITIES
            and visible_to_students({"status": listing.status})
        )
        or (
            (listing.contact_email, listing.title)
            in _SEEDED_PENDING_LISTINGS_WITH_PHOTOS
            and listing.status in _PENDING_LISTING_STATUSES
        )
    ]
    if not seeded_listings_with_photos:
        return False

    updated = False
    for listing in seeded_listings_with_photos:
        seeded_photo_keys = _seed_listing_photos(listing.title)
        existing_photos = [
            photo.strip()
            for photo in listing.photos.split(",")
            if photo.strip()
            and photo.strip() not in _SEEDED_PLACEHOLDER_PHOTOS
            and not photo.strip().startswith(_SEEDED_LISTING_PHOTO_PREFIX)
        ]
        photos = ",".join(dict.fromkeys([*existing_photos, *seeded_photo_keys]))
        if listing.photos != photos:
            listing.photos = photos
            session.add(listing)
            updated = True
    return updated


def seed(*, reset: bool = False) -> None:
    import app.models  # noqa: F401

    if reset:
        try:
            drop_all()
        except SQLAlchemyError as exc:
            logger.debug("Could not drop tables before seeding: %s", exc)
    ensure_db_and_tables()

    password_hashes = {}
    for _, _, password, *_ in USERS:
        if password not in password_hashes:
            password_hashes[password] = encrypt_password(password)

    with Session(engine) as session:
        existing = session.exec(select(User)).first()
        if existing and not reset:
            seeded_usernames = {
                username
                for username, _, _, role, *_ in USERS
                if role in {"student", "landlord"}
            }
            seeded_users = session.exec(
                select(User).where(User.username.in_(seeded_usernames))
            ).all()
            updated_users = False
            for user in seeded_users:
                if user.role not in {"student", "landlord"}:
                    continue
                seeded_picture = f"avatars/seeded/{user.username}.webp"
                if user.profile_picture not in {None, seeded_picture}:
                    continue
                profile_picture = _seed_profile_picture(user.username)
                if user.profile_picture != profile_picture:
                    user.profile_picture = profile_picture
                    session.add(user)
                    updated_users = True
            updated_listings = _backfill_seeded_listing_photos(session)
            updated_addresses = _backfill_seeded_listing_addresses(session)
            updated_descriptions = _backfill_seeded_listing_descriptions(session)
            if (
                updated_users
                or updated_listings
                or updated_addresses
                or updated_descriptions
            ):
                session.commit()
            return

        profile_pictures = {
            username: _seed_profile_picture(username)
            for username, _, _, role, *_ in USERS
            if role in {"student", "landlord"}
        }
        for username, email, password, role, name, sid, prov in USERS:
            session.add(
                User(
                    username=username,
                    email=email,
                    password=password_hashes[password],
                    role=role,
                    display_name=name,
                    profile_picture=profile_pictures.get(username),
                    student_id=sid,
                    provisional=prov,
                )
            )
        session.commit()

        users_by_email = {user.email: user for user in session.exec(select(User)).all()}
        for owner_email, title, area, price, amenities, status, phone, photos, created_at in LISTINGS:
            owner = users_by_email[owner_email]
            listing_identity = (owner_email, title)
            address = _SEEDED_LISTING_ADDRESSES.get(listing_identity, "")
            description = _SEEDED_LISTING_DESCRIPTIONS.get(listing_identity, "")
            if visible_to_students({"status": status}) or (
                listing_identity in _SEEDED_PENDING_LISTINGS_WITH_PHOTOS
                and status in _PENDING_LISTING_STATUSES
            ):
                photos = ",".join(_seed_listing_photos(title))
            session.add(
                Listing(
                    landlord_id=owner.id,
                    title=title,
                    description=description,
                    area=area,
                    address=address,
                    price=price,
                    amenities=amenities,
                    contact_phone=phone,
                    contact_email=owner_email,
                    photos=photos,
                    created_at=created_at,
                    **fields_for_status(status),
                )
            )
        session.commit()


if __name__ == "__main__":
    seed(reset=True)
    print("Seeded student-accommodation demo data")
