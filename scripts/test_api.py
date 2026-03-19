"""
Test script that exercises all API endpoints with mock data.
Designed for local development with SKIP_AUTH=true.

Usage:
    ENV=development SKIP_AUTH=true python scripts/test_api.py

Requires the API server to be running on localhost:8000.
"""

import json
import sys
import time

import httpx

BASE_URL = "http://localhost:8000"
HEADERS = {
    "Content-Type": "application/json",
    "X-Telegram-Init-Data": "mock_data_for_dev",
}


def test_health():
    """Test the health check endpoint."""
    print("\n=== Health Check ===")
    resp = httpx.get(f"{BASE_URL}/health")
    print(f"Status: {resp.status_code}")
    print(f"Body: {json.dumps(resp.json(), indent=2)}")
    assert resp.status_code == 200, f"Health check failed: {resp.status_code}"
    return True


def test_user_init():
    """Test POST /api/user/init for a new user."""
    print("\n=== User Init (New User) ===")
    resp = httpx.post(
        f"{BASE_URL}/api/user/init",
        headers=HEADERS,
        json={"lang": "en", "ref": None},
    )
    print(f"Status: {resp.status_code}")
    data = resp.json()
    print(f"Body: {json.dumps(data, indent=2)}")
    assert resp.status_code == 200, f"Init failed: {resp.status_code}"
    assert "user_id" in data
    assert "has_result" in data
    assert "free_submits_used" in data
    return data


def test_user_submit():
    """Test POST /api/user/submit with sample quiz answers."""
    print("\n=== User Submit ===")
    print("(This may take up to 90s for GPT generation...)")

    body = {
        "gender": "female",
        "birth_year": 1998,
        "zodiac": "scorpio",
        "rel_history": 2,
        "current_status": "single",
        "emotion": "melancholy",
        "quiz_answers": [4, 3, 4, 5, 2, 4, 2, 3, 3, 5],
        "lang": "en",
    }

    resp = httpx.post(
        f"{BASE_URL}/api/user/submit",
        headers=HEADERS,
        json=body,
        timeout=120.0,  # Long timeout for GPT generation
    )
    print(f"Status: {resp.status_code}")
    data = resp.json()
    print(f"Body: {json.dumps(data, indent=2)}")

    if resp.status_code == 200:
        assert "blink_code" in data
        assert "mbti" in data
        assert "attachment" in data
        assert "profile" in data
        assert "eq_score" in data
        print(f"\n  MBTI: {data['mbti']}")
        print(f"  Attachment: {data['attachment']}")
        print(f"  Blink Code: {data['blink_code']}")
        print(f"  EQ Score: {data['eq_score']}")
        print(f"  Poetic Name: {data['poetic_name']}")
    elif resp.status_code == 402:
        print("  Payment required (free submits exhausted)")

    return data


def test_user_init_existing():
    """Test POST /api/user/init for an existing user with profile."""
    print("\n=== User Init (Existing User) ===")
    resp = httpx.post(
        f"{BASE_URL}/api/user/init",
        headers=HEADERS,
        json={"lang": "en"},
    )
    print(f"Status: {resp.status_code}")
    data = resp.json()
    print(f"has_result: {data.get('has_result')}")
    if data.get("has_result"):
        print(f"  MBTI: {data.get('mbti')}")
        print(f"  Blink Code: {data.get('blink_code')}")
        print(f"  EQ Score: {data.get('eq_score')}")
    return data


def test_user_lookup(blink_code: str):
    """Test GET /api/user/lookup with a blink code."""
    print(f"\n=== User Lookup: {blink_code} ===")
    resp = httpx.get(
        f"{BASE_URL}/api/user/lookup",
        headers=HEADERS,
        params={"code": blink_code},
    )
    print(f"Status: {resp.status_code}")
    data = resp.json()
    print(f"Body: {json.dumps(data, indent=2)}")
    return data


def test_user_lookup_not_found():
    """Test GET /api/user/lookup with an invalid code."""
    print("\n=== User Lookup (Not Found) ===")
    resp = httpx.get(
        f"{BASE_URL}/api/user/lookup",
        headers=HEADERS,
        params={"code": "BLINK-ZZZZZZ"},
    )
    print(f"Status: {resp.status_code}")
    assert resp.status_code == 404, f"Expected 404, got {resp.status_code}"
    return True


def test_retest_invoice():
    """Test POST /api/user/retest-invoice."""
    print("\n=== Retest Invoice ===")
    resp = httpx.post(
        f"{BASE_URL}/api/user/retest-invoice",
        headers=HEADERS,
    )
    print(f"Status: {resp.status_code}")
    data = resp.json()
    print(f"Body: {json.dumps(data, indent=2)}")
    return data


def test_compat_invoice(code_a: str, code_b: str):
    """Test POST /api/compat/invoice."""
    print(f"\n=== Compat Invoice: {code_a} × {code_b} ===")
    resp = httpx.post(
        f"{BASE_URL}/api/compat/invoice",
        headers=HEADERS,
        json={"code_a": code_a, "code_b": code_b},
    )
    print(f"Status: {resp.status_code}")
    data = resp.json()
    print(f"Body: {json.dumps(data, indent=2)}")
    return data


def test_compat_status(report_id: str):
    """Test GET /api/compat/status/:id."""
    print(f"\n=== Compat Status: {report_id} ===")
    resp = httpx.get(
        f"{BASE_URL}/api/compat/status/{report_id}",
        headers=HEADERS,
    )
    print(f"Status: {resp.status_code}")
    data = resp.json()
    print(f"Body status: {data.get('status')}")
    return data


def test_compat_history():
    """Test GET /api/compat/history."""
    print("\n=== Compat History ===")
    resp = httpx.get(
        f"{BASE_URL}/api/compat/history",
        headers=HEADERS,
    )
    print(f"Status: {resp.status_code}")
    data = resp.json()
    print(f"Reports: {len(data.get('history', []))}")
    return data


def main():
    """Run all tests in sequence."""
    print("=" * 60)
    print("  Blink.MBTI API Test Suite")
    print("=" * 60)
    print(f"Base URL: {BASE_URL}")
    print("Note: Requires ENV=development and SKIP_AUTH=true")

    try:
        # 1. Health check
        test_health()

        # 2. Init new user
        init_data = test_user_init()

        # 3. Submit quiz
        submit_data = test_user_submit()

        if submit_data.get("blink_code"):
            blink_code = submit_data["blink_code"]

            # 4. Init existing user
            test_user_init_existing()

            # 5. Lookup
            test_user_lookup(blink_code)

            # 6. Lookup not found
            test_user_lookup_not_found()

            # 7. Retest invoice (will fail without BOT_TOKEN, that's ok)
            try:
                test_retest_invoice()
            except Exception as e:
                print(f"  (Expected failure without BOT_TOKEN: {e})")

            # 8. Compat history
            test_compat_history()

        print("\n" + "=" * 60)
        print("  All tests completed!")
        print("=" * 60)

    except httpx.ConnectError:
        print(f"\nERROR: Cannot connect to {BASE_URL}")
        print("Make sure the API server is running:")
        print("  cd blink-backend && ENV=development SKIP_AUTH=true uvicorn app.main:app --reload")
        sys.exit(1)
    except Exception as e:
        print(f"\nERROR: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
