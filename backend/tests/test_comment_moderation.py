from sqlalchemy import func, select
from test_lists_api import client, db, register  # noqa: F401
from test_queue import lib_track, mk_artist

from app.config import get_moderation_settings
from app.models import CommentReport, TrackComment, User, UserBlock
from app.ratelimit import get_comment_limiter


def _agreed(client, email):  # noqa: F811
    h = register(client, email)
    assert client.post("/me/terms", headers=h).status_code == 204
    return h


def _setup(client, db, tag):  # noqa: F811
    """Yazar + parça + bir yorum; (yazar_başlığı, parça, yorum_id) döner."""
    h = _agreed(client, f"{tag}a@example.com")
    t = lib_track(db, f"{tag}a@example.com", f"ZZM{tag}00000001", mk_artist(db, f"MA{tag}"), "P")
    c = client.post(f"/tracks/{t.id}/comments", json={"body": "yorum"}, headers=h).json()
    return h, t, c["id"]


def _items(client, t, h):  # noqa: F811
    return client.get(f"/tracks/{t.id}/comments", headers=h).json()["items"]


def test_terms_required_and_me_flag(client, db):  # noqa: F811
    h = register(client, "m1@example.com")
    assert client.get("/me", headers=h).json()["terms_accepted"] is False
    t = lib_track(db, "m1@example.com", "ZZM100000001", mk_artist(db, "M1"), "P")
    r = client.post(f"/tracks/{t.id}/comments", json={"body": "x"}, headers=h)
    assert r.status_code == 403 and r.json()["detail"] == "Kullanım koşullarını onayla"
    assert client.post("/me/terms", headers=h).status_code == 204
    assert client.post("/me/terms", headers=h).status_code == 204  # idempotent
    assert client.get("/me", headers=h).json()["terms_accepted"] is True
    assert client.post(f"/tracks/{t.id}/comments", json={"body": "x"}, headers=h).status_code == 201


def test_report_idempotent_self_and_missing(client, db):  # noqa: F811
    ha, t, cid = _setup(client, db, "r")
    hb = _agreed(client, "rb@example.com")
    spam = {"reason": "spam"}
    assert client.post(f"/comments/{cid}/report", json=spam, headers=hb).status_code == 204
    assert client.post(f"/comments/{cid}/report", headers=hb).status_code == 204
    n = db.scalar(select(func.count()).select_from(CommentReport))
    assert n == 1
    assert client.post(f"/comments/{cid}/report", headers=ha).status_code == 400
    assert client.post("/comments/999999999/report", headers=hb).status_code == 404
    long = {"reason": "x" * 201}
    assert client.post(f"/comments/{cid}/report", json=long, headers=hb).status_code == 422
    assert len(_items(client, t, hb)) == 1  # eşik altında görünür


def test_report_threshold_hides_comment(client, db, monkeypatch):  # noqa: F811
    monkeypatch.setenv("MODERATION_REPORT_HIDE_THRESHOLD", "2")
    ha, t, cid = _setup(client, db, "h")
    h1, h2 = _agreed(client, "h1@example.com"), _agreed(client, "h2@example.com")
    get_moderation_settings.cache_clear()
    assert get_moderation_settings().report_hide_threshold == 2
    assert client.post(f"/comments/{cid}/report", headers=h1).status_code == 204
    db.expire_all()
    assert db.get(TrackComment, cid).hidden_at is None
    r = client.post(f"/comments/{cid}/report", headers=h1)  # aynı kişi sayıyı artırmaz
    assert r.status_code == 204
    db.expire_all()
    assert db.get(TrackComment, cid).hidden_at is None
    assert client.post(f"/comments/{cid}/report", headers=h2).status_code == 204
    db.expire_all()
    assert db.get(TrackComment, cid).hidden_at is not None
    assert _items(client, t, h1) == []
    own = _items(client, t, ha)
    assert len(own) == 1 and own[0]["hidden"] is True
    assert client.post(f"/comments/{cid}/report", headers=h1).status_code == 404  # gizli
    assert client.post(f"/comments/{cid}/block", headers=h1).status_code == 404  # sızıntı yok
    assert db.scalar(select(func.count()).select_from(UserBlock)) == 0
    get_moderation_settings.cache_clear()


def test_block_filters_list_and_unblock(client, db):  # noqa: F811
    ha, t, cid = _setup(client, db, "b")
    hb = _agreed(client, "bb@example.com")
    assert client.post(f"/comments/{cid}/block", headers=ha).status_code == 400
    assert client.post("/comments/999999999/block", headers=hb).status_code == 404
    assert client.post(f"/comments/{cid}/block", headers=hb).status_code == 204
    assert client.post(f"/comments/{cid}/block", headers=hb).status_code == 204  # idempotent
    assert db.scalar(select(func.count()).select_from(UserBlock)) == 1
    assert _items(client, t, hb) == []
    assert len(_items(client, t, ha)) == 1  # engelleyen dışındakiler etkilenmez
    blocks = client.get("/me/blocks", headers=hb).json()
    assert len(blocks) == 1 and blocks[0]["author"].startswith("Tını #")
    assert client.get("/me/blocks", headers=ha).json() == []
    assert client.delete(f"/me/blocks/{blocks[0]['id']}", headers=ha).status_code == 404
    assert client.delete(f"/me/blocks/{blocks[0]['id']}", headers=hb).status_code == 204
    assert client.delete(f"/me/blocks/{blocks[0]['id']}", headers=hb).status_code == 404
    assert len(_items(client, t, hb)) == 1


def test_comment_rate_limit(client, db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(get_comment_limiter(), "limit", 2)
    h = _agreed(client, "rl@example.com")
    t = lib_track(db, "rl@example.com", "ZZM300000001", mk_artist(db, "RL"), "P")
    url = f"/tracks/{t.id}/comments"
    assert client.post(url, json={"body": "1"}, headers=h).status_code == 201
    assert client.post(url, json={"body": "2"}, headers=h).status_code == 201
    r = client.post(url, json={"body": "3"}, headers=h)
    assert r.status_code == 429 and "Retry-After" in r.headers


def test_account_deletion_cascades_moderation(client, db):  # noqa: F811
    ha, t, cid = _setup(client, db, "d")
    hb = _agreed(client, "db@example.com")
    assert client.post(f"/comments/{cid}/report", headers=hb).status_code == 204
    assert client.post(f"/comments/{cid}/block", headers=hb).status_code == 204
    uid = db.scalar(select(User.id).where(User.email == "da@example.com"))
    db.delete(db.get(User, uid))
    db.flush()
    for model in (TrackComment, CommentReport, UserBlock):
        assert db.scalar(select(func.count()).select_from(model)) == 0
