"""Test Flixtor Login Flow with httpx"""
import base64
import httpx
credentials = None
raise SystemExit("Live provider probe disabled. Use mocked provider tests instead.")

def login_with_httpx():
    """Try to login using HTTP Basic Auth and see what happens"""
    print("\n=== Testing VIP domain via browser simulation ===\n")
    
    # Test 1: Try to visit search page without auth
    print("Test 1: Visit search page without auth")
    with httpx.Client(follow_redirects=False) as client:
        response = client.get("https://flixtor.vip/api/v2/search/breaking-bad/", follow_redirects=False)
        print(f"  URL: https://flixtor.vip/api/v2/search/breaking-bad/")
        print(f"  Status: {response.status_code}")
        print(f"  Location: {response.headers.get('location')}")
        
    # Test 2: Try to login with Basic Auth
    print("\nTest 2: Login via HTTP Basic Auth")
    auth = base64.b64encode(credentials.encode()).decode()
    
    with httpx.Client(follow_redirects=False) as client:
        headers = {
            "Authorization": f"Basic {auth}",
            "Content-Type": "application/x-www-form-urlencoded",
        }
        
        # Try the login form endpoint if it exists
        response = client.get("https://flixtor.vip/login/", follow_redirects=False, headers=headers)
        print(f"  Login page without auth: {response.status_code}")
        print(f"  Location: {response.headers.get('location')}")
        
    # Test 3: Try media endpoint without auth (might be public)
    print("\nTest 3: Media lookup without auth")
    with httpx.Client(follow_redirects=False) as client:
        response = client.get("https://flixtor.vip/api/v2/media/213/", follow_redirects=False, headers=headers)
        print(f"  Media API: {response.status_code}")
        if response.status_code == 200:
            # Check if it's JSON or HTML
            content_type = response.headers.get("content-type", "")
            print(f"  Content-Type: {content_type}")
            data = response.json() if "application/json" in content_type else None
            if data and isinstance(data, dict):
                print(f"  Response keys (first 5): {list(data.keys())[:5]}")

if __name__ == "__main__":
    login_with_httpx()
