"""Test Flixtor Search API"""
import httpx
import base64

# Use placeholder credentials - you will need to test with real values
credentials = None
raise SystemExit("Live provider probe disabled. Use mocked provider tests instead.")

titles = ["Breaking Bad", "The Walking Dead"]

for title in titles:
    print(f"\nTesting: {title}")
    try:
        url = f"https://www.flixtor.com/api/v2/search/{title}/"
        auth = base64.b64encode((credentials).encode()).decode()
        
        with httpx.Client(
            base_url="https://www.flixtor.com/api/v2/search/",
            headers={"Authorization": f"Basic {auth}", "Accept": "application/json"},
            timeout=30.0,
            follow_redirects=True
        ) as client:
            response = client.get(f"{title}/")
            
            print(f"  Status code: {response.status_code}")
            
            if response.status_code == 200:
                data = response.json()
                
                # Show structure
                print(f"\n  Response keys at top level: {list(data.keys())[:10] if isinstance(data, dict) else type(data).__name__}")
                
                if "data" in data and isinstance(data["data"], list):
                    result = data["data"][0] if len(data["data"]) > 0 else {}
                    print(f"\n  First result type: {type(result).__name__}")
                    
                    keys = list(result.keys())
                    print(f"  Result keys ({len(keys)}): {
.join(keys)}")
                    
                    # Check for ID fields
                    id_fields = [k.lower() for k in keys if any(x in k for x in [
id, tmdb, imdb, flixtor])]
                    if id_fields:
                        print(f"  Potential ID field names found: {id_fields}")
                        
                        # Show actual values if these fields exist
                        for kf in [k for k in keys if any(x in str(k).lower() for x in [id, tmdb, imdb])]:
                            val = result.get(kf)
                            print(f"    {kf} = {val}")
                    
                    else:
                        # Show the actual keys to find what ID structure exists
                        if isinstance(result, dict):
                            print(f"\n  All keys and their types:")
                            for k, v in result.items():
                                t = type(v).__name__
                                s = len(str(v)) if isinstance(v, str) else ""
                                print(f"    {k:20} : {t:15} ({s} chars)")
                
                else:
                    print("  No data array in response")
            else:
                try:
                    error = response.json()
                    print(f"  Error response: {error}")
                except:
                    pass
                    
    except Exception as e:
        print(f"  Exception: {e}")

print("\n\n=== Done ===\nCheck if response contains TMDB/IMDb IDs")
