"""
tests/test_watchlist.py — CineLog

Tests for the watchlist service. Structured to mirror tests/test_collection.py:
same in-memory-app / sample_user / sample_film fixtures, same assertion style.
"""

import pytest
from app import create_app, db
from models import User, Film, WatchlistEntry
from services.watchlist_service import (
    add_to_watchlist,
    remove_from_watchlist,
    get_watchlist,
    AlreadyInWatchlistError,
    NotInWatchlistError,
)
from services.collection_service import FilmNotFoundError


@pytest.fixture
def app():
    """Create an isolated test app with an in-memory database."""
    app = create_app(config={
        "TESTING": True,
        "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
    })
    with app.app_context():
        db.create_all()
        yield app
        db.session.remove()
        db.drop_all()


@pytest.fixture
def sample_user(app):
    """A user to use in tests."""
    with app.app_context():
        user = User(username="testuser", email="test@example.com")
        db.session.add(user)
        db.session.commit()
        return user.id


@pytest.fixture
def sample_film(app):
    """A film to use in tests."""
    with app.app_context():
        film = Film(title="Paddington 2", year=2017, genre="Comedy")
        db.session.add(film)
        db.session.commit()
        return film.id


# ── Basic add (happy path) ────────────────────────────────────────────────────

def test_add_to_watchlist_creates_entry(app, sample_user, sample_film):
    """
    Adding a valid film should create a WatchlistEntry in the database.
    """
    with app.app_context():
        entry = add_to_watchlist(user_id=sample_user, film_id=sample_film)

        assert entry is not None
        assert entry.user_id == sample_user
        assert entry.film_id == sample_film

        # Verify it persisted
        in_db = WatchlistEntry.query.filter_by(
            user_id=sample_user, film_id=sample_film
        ).first()
        assert in_db is not None


# ── Deduplication ─────────────────────────────────────────────────────────────

def test_add_to_watchlist_duplicate_raises(app, sample_user, sample_film):
    """
    Adding the same film twice should raise AlreadyInWatchlistError,
    not silently create a duplicate entry.
    """
    with app.app_context():
        add_to_watchlist(user_id=sample_user, film_id=sample_film)

        with pytest.raises(AlreadyInWatchlistError):
            add_to_watchlist(user_id=sample_user, film_id=sample_film)

        # Confirm only one entry exists
        count = WatchlistEntry.query.filter_by(
            user_id=sample_user, film_id=sample_film
        ).count()
        assert count == 1


# ── Nonexistent film ──────────────────────────────────────────────────────────
# This is the equivalent of test_add_to_collection_nonexistent_film_raises,
# which Comment 3 asked for.

def test_add_to_watchlist_nonexistent_film_raises(app, sample_user):
    """
    Adding a film_id that doesn't exist in the database should raise
    FilmNotFoundError, not a database integrity error.
    """
    with app.app_context():
        fake_film_id = "00000000-0000-0000-0000-000000000000"

        with pytest.raises(FilmNotFoundError):
            add_to_watchlist(user_id=sample_user, film_id=fake_film_id)


# ── Edge case: deduplication is scoped per user ───────────────────────────────
# Extra (unrequested) test. See the "second test" section of pr-response.md
# for why this case was chosen.

def test_two_users_can_watchlist_same_film(app, sample_film):
    """
    The unique constraint / dedup check is on (user_id, film_id) — not on
    film_id alone. Two different users must each be able to add the same film
    to their own watchlist without a conflict.
    """
    with app.app_context():
        alice = User(username="alice", email="alice@example.com")
        bob = User(username="bob", email="bob@example.com")
        db.session.add_all([alice, bob])
        db.session.commit()

        entry_a = add_to_watchlist(user_id=alice.id, film_id=sample_film)
        entry_b = add_to_watchlist(user_id=bob.id, film_id=sample_film)

        assert entry_a.user_id != entry_b.user_id
        total = WatchlistEntry.query.filter_by(film_id=sample_film).count()
        assert total == 2


# ── remove_from_watchlist (stretch feature) ───────────────────────────────────

def test_remove_from_watchlist_deletes_entry(app, sample_user, sample_film):
    """
    Removing a film that is on the watchlist should delete the entry
    and return True.
    """
    with app.app_context():
        add_to_watchlist(user_id=sample_user, film_id=sample_film)

        result = remove_from_watchlist(user_id=sample_user, film_id=sample_film)

        assert result is True
        remaining = WatchlistEntry.query.filter_by(
            user_id=sample_user, film_id=sample_film
        ).count()
        assert remaining == 0


# ── Visibility toggle (stretch feature) ───────────────────────────────────────

def test_add_to_watchlist_defaults_to_public(app, sample_user, sample_film):
    """Without an explicit public flag, entries default to public=True."""
    with app.app_context():
        entry = add_to_watchlist(user_id=sample_user, film_id=sample_film)
        assert entry.public is True


def test_add_to_watchlist_respects_explicit_private(app, sample_user, sample_film):
    """Callers can opt into a private entry by passing public=False."""
    with app.app_context():
        entry = add_to_watchlist(
            user_id=sample_user, film_id=sample_film, public=False
        )
        assert entry.public is False


# ── Sort order (Comment 5 decision) ───────────────────────────────────────────

def test_get_watchlist_defaults_to_newest_first(app, sample_user):
    """
    get_watchlist() defaults to date_added descending (most recently added
    first), matching the queue-oriented decision in pr-response.md (Comment 5).
    """
    with app.app_context():
        from datetime import datetime, timezone, timedelta

        film_a = Film(title="Alien", year=1979, genre="Horror")
        film_b = Film(title="Blade Runner", year=1982, genre="Sci-Fi")
        db.session.add_all([film_a, film_b])
        db.session.commit()

        earlier = datetime.now(timezone.utc) - timedelta(days=5)
        later = datetime.now(timezone.utc)

        db.session.add_all([
            WatchlistEntry(user_id=sample_user, film_id=film_a.id, date_added=earlier),
            WatchlistEntry(user_id=sample_user, film_id=film_b.id, date_added=later),
        ])
        db.session.commit()

        titles = [f["title"] for f in get_watchlist(sample_user)]
        # Blade Runner was added later, so it comes first by default.
        assert titles == ["Blade Runner", "Alien"]

        # ?sort=title flips to alphabetical.
        titles_alpha = [f["title"] for f in get_watchlist(sample_user, sort="title")]
        assert titles_alpha == ["Alien", "Blade Runner"]


def test_remove_from_watchlist_not_present_raises(app, sample_user, sample_film):
    """
    Removing a film that was never added should raise NotInWatchlistError,
    mirroring remove_from_collection's NotInCollectionError behavior.
    """
    with app.app_context():
        with pytest.raises(NotInWatchlistError):
            remove_from_watchlist(user_id=sample_user, film_id=sample_film)
