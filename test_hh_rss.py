
import requests

url = "https://hh.ru/search/vacancy/rss"

params = {
    "text": "техническая поддержка",
    "area": 113
}

headers = {
    "User-Agent": "Mozilla/5.0"
}

try:
    response = requests.get(
        url,
        params=params,
        headers=headers,
        timeout=30
    )

    print("STATUS:", response.status_code)
    print("CONTENT TYPE:", response.headers.get("Content-Type"))
    print("URL:", response.url)
    print("\nRESPONSE:")
    print(response.text[:2000])

except requests.RequestException as error:
    print("CONNECTION ERROR:", error)
