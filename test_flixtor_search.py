"""Test Flixtor Search and Media API with real credentials"""
import base64
import httpx

# Use real credentials from .env
credentials = None
raise SystemExit("Live provider probe disabled. Use mocked provider tests instead.")

print(f"\n{'='*60}")
print("Testing VIP domain - see what the login page requires")
try:
    url = f"https://flixtor.vip/api/v2/search/"
    
    with httpx.Client(
        base_url="https://flixtor.vip/",
        headers={"Accept": "*/*"},
        timeout=30.0,
        follow_redirects=False
    ) as client:
        response = client.get("/", follow_redirects=False)
        
        print(f"\n  Status code: {response.status_code}")
        print(f"  Location: {response.headers.get('location')}")
        print("\n  HTML (first 3000 chars):")
        # Extract any API-related form or JavaScript
        html = response.text
        if "<form" in html.lower():
            for i, line in enumerate(html.split('\n')[:100]):
                if 'form' in line.lower() or 'input' in line.lower():
                    print(f"{i}: {line}")
        else:
            print(html[:3000])
except Exception as e:
    import traceback
    print(f"  Error: {e}")
    traceback.print_exc()
