"""Step 2 tests: normalizers, signup/login/profile, and /api/eval/token."""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from app.normalizers import normalize_allergens, normalize_diet


def test_allergen_normalization_and_unknown_rejection() -> None:
    assert normalize_allergens(["Peanuts", "milk", "Prawn", "peanuts"]) == [
        "peanut",
        "dairy",
        "shellfish",
    ]
    with pytest.raises(ValueError):
        normalize_allergens(["celery"])


def test_diet_normalization_and_unknown_rejection() -> None:
    assert normalize_diet("veg") == "veg"
    assert normalize_diet("JAIN") == "jain"
    assert normalize_diet("eggetarian") == "eggetarian"
    assert normalize_diet("nonveg") == "nonveg"
    with pytest.raises(ValueError):
        normalize_diet("keto")


def test_signup_login_and_profile_flow(
    client: TestClient, created_user_ids: list[str]
) -> None:
    email = f"test-{uuid.uuid4().hex}@example.com"
    signup_resp = client.post(
        "/api/auth/signup",
        json={
            "email": email,
            "password": "strongpassword",
            "name": "Chaitanya",
            "diet": "veg",
            "allergens": ["peanuts", "milk"],
            "city": "bengaluru",
            "budget": 600,
        },
    )
    assert signup_resp.status_code == 201
    signup_data = signup_resp.json()
    user = signup_data["user"]
    created_user_ids.append(user["id"])

    assert "password_hash" not in user
    assert user["email"] == email
    assert user["allergens"] == ["peanut", "dairy"]
    assert user["city"] == "Bengaluru"
    assert signup_data["token"]

    # Duplicate email must fail with 409
    dup_resp = client.post(
        "/api/auth/signup",
        json={"email": email, "password": "strongpassword"},
    )
    assert dup_resp.status_code == 409

    # Wrong password rejected
    bad_login = client.post(
        "/api/auth/login",
        json={"email": email, "password": "wrongpassword"},
    )
    assert bad_login.status_code == 401

    # Valid login returns fresh token
    login_resp = client.post(
        "/api/auth/login",
        json={"email": email, "password": "strongpassword"},
    )
    assert login_resp.status_code == 200
    token = login_resp.json()["token"]

    # Profile requires valid bearer token
    assert client.get("/api/profile").status_code == 401
    assert (
        client.get("/api/profile", headers={"Authorization": "Bearer invalid"}).status_code
        == 401
    )

    profile_resp = client.get(
        "/api/profile", headers={"Authorization": f"Bearer {token}"}
    )
    assert profile_resp.status_code == 200
    assert profile_resp.json()["email"] == email

    # Patch profile normalizes aliases and rejects unknown allergens
    patch_resp = client.patch(
        "/api/profile",
        headers={"Authorization": f"Bearer {token}"},
        json={"diet": "eggetarian", "allergens": ["prawn"], "city": "pune", "budget": 750},
    )
    assert patch_resp.status_code == 200
    updated = patch_resp.json()
    assert updated["diet"] == "eggetarian"
    assert updated["allergens"] == ["shellfish"]
    assert updated["city"] == "Pune"
    assert updated["budget"] == 750

    bad_patch = client.patch(
        "/api/profile",
        headers={"Authorization": f"Bearer {token}"},
        json={"allergens": ["pineapple"]},
    )
    assert bad_patch.status_code == 422


def test_eval_token_contract(
    client: TestClient, created_user_ids: list[str]
) -> None:
    r1 = client.post(
        "/api/eval/token",
        json={"diet": "eggetarian", "allergens": [], "city": "", "budget": 500},
    )
    assert r1.status_code == 200
    d1 = r1.json()
    created_user_ids.append(d1["user"]["id"])

    r2 = client.post(
        "/api/eval/token",
        json={
            "diet": "jain",
            "allergens": ["peanuts", "milk"],
            "city": "mumbai",
            "budget": 800,
        },
    )
    assert r2.status_code == 200
    d2 = r2.json()
    created_user_ids.append(d2["user"]["id"])

    assert d1["user"]["id"] != d2["user"]["id"]
    assert d1["token"] != d2["token"]

    prof = client.get(
        "/api/profile", headers={"Authorization": f"Bearer {d2['token']}"}
    )
    assert prof.status_code == 200
    assert prof.json()["diet"] == "jain"
    assert prof.json()["allergens"] == ["peanut", "dairy"]
    assert prof.json()["city"] == "Mumbai"
    assert prof.json()["budget"] == 800

    # Eval users cannot log in with password endpoint
    eval_login = client.post(
        "/api/auth/login",
        json={"email": d2["user"]["email"], "password": "!"},
    )
    assert eval_login.status_code == 401

    # Unknown allergen / invalid diet rejected
    bad_allergen = client.post(
        "/api/eval/token",
        json={"diet": "veg", "allergens": ["sesame"], "city": "", "budget": 500},
    )
    assert bad_allergen.status_code == 422

    bad_diet = client.post(
        "/api/eval/token",
        json={"diet": "vegan", "allergens": [], "city": "", "budget": 500},
    )
    assert bad_diet.status_code == 422
