from sqlalchemy import func, select
from test_comment_moderation import _agreed, _setup
from test_lists_api import client, db, register  # noqa: F401

from app.jobs.delete_user import delete_user
from app.models import (
    AppFeedback,
    CommentReport,
    TrackComment,
    User,
    UserBlock,
    UserSession,
    UserSongKey,
)


def test_delete_user_removes_personal_data(client, db):  # noqa: F811
    h = register(client, "del1@example.com")
    client.post(
        "/feedback",
        json={"kind": "bug", "screen": "home", "app_version": "0.1.0", "message": "deneme"},
        headers=h,
    )
    uid = db.scalar(select(User.id).where(User.email == "del1@example.com"))
    db.add(UserSongKey(user_id=uid, key_hash="a" * 64))
    other = register(client, "del2@example.com")  # noqa: F841
    oid = db.scalar(select(User.id).where(User.email == "del2@example.com"))
    db.add(UserBlock(blocker_id=uid, blocked_id=oid))
    db.add(UserBlock(blocker_id=oid, blocked_id=uid))
    db.commit()
    sessions = select(func.count()).select_from(UserSession).where(UserSession.user_id == uid)
    assert db.scalar(sessions) > 0
    assert delete_user(db, "del1@example.com") is True
    assert db.scalar(select(User).where(User.email == "del1@example.com")) is None
    for model in (AppFeedback, UserSession, UserSongKey):
        assert db.scalar(select(func.count()).select_from(model).where(model.user_id == uid)) == 0
    assert db.scalar(select(func.count()).select_from(UserBlock)) == 0  # her iki yön gider


def test_delete_user_unknown_email(db):  # noqa: F811
    assert delete_user(db, "yok@example.com") is False


def test_delete_reporter_removes_report_keeps_comment(client, db):  # noqa: F811
    _, _, cid = _setup(client, db, "x")
    hb = _agreed(client, "xr@example.com")
    assert client.post(f"/comments/{cid}/report", headers=hb).status_code == 204
    assert db.scalar(select(func.count()).select_from(CommentReport)) == 1
    assert delete_user(db, "xr@example.com") is True
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(CommentReport)) == 0
    assert db.get(TrackComment, cid) is not None  # yorum yazarı silinmedi
