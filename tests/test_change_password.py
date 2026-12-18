import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from backend.auth.dtos import ChangePasswordRequest
from backend.auth.models import User
from backend.auth.service import change_password
from backend.core.database import get_db
from backend.core.security import create_access_token, hash_password
from backend.main import app


@pytest.fixture
def account(db_session):
    old_password = "original-secret"
    user = User(email="account@example.com", hashed_password=hash_password(old_password))
    db_session.add(user)
    db_session.commit()
    return user, old_password


def test_change_password_requires_current_password_and_updates_login(
    account, db_session, monkeypatch
):
    user, old_password = account
    sessions = sessionmaker(bind=db_session.get_bind())

    def read_db():
        with sessions() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_db, read_db)
    client = TestClient(app, root_path="/gateway")
    headers = {"Authorization": f"Bearer {create_access_token(user.id)}"}
    path = "/gateway/auth/change-password"
    new_password = "new-secret-password"
    payload = {"current_password": old_password, "new_password": new_password}

    assert client.post(path, json=payload).status_code == 401
    response = client.post(
        path, headers=headers, json={**payload, "current_password": "incorrect"}
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "Current password is incorrect."

    invalid_password = "short!"
    response = client.post(
        path, headers=headers, json={**payload, "new_password": invalid_password}
    )
    assert response.status_code == 422
    assert invalid_password not in response.text
    response = client.post(
        path, headers=headers, json={"current_password": old_password}
    )
    assert response.status_code == 422
    assert old_password not in response.text

    response = client.post(path, headers=headers, json=payload)
    assert response.status_code == 204
    assert not response.content
    old_login = client.post(
        "/gateway/auth/login", json={"email": user.email, "password": old_password}
    )
    new_login = client.post(
        "/gateway/auth/login", json={"email": user.email, "password": new_password}
    )
    assert old_login.status_code == 401
    assert new_login.status_code == 200


def test_stale_password_change_cannot_overwrite_new_password(account, db_session):
    user, old_password = account
    sessions = sessionmaker(bind=db_session.get_bind())

    first_change = ChangePasswordRequest(
        current_password=old_password, new_password="first-password"
    )
    second_change = ChangePasswordRequest(
        current_password=old_password, new_password="second-password"
    )
    with sessions() as first_write:
        change_password(first_write, user, first_change)

    with sessions() as second_write, pytest.raises(HTTPException) as error:
        change_password(second_write, user, second_change)
    assert error.value.status_code == 409
