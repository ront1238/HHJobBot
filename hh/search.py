
import json
import requests
from pathlib import Path
from datetime import datetime

BASE_DIR = Path(__file__).resolve().parent.parent
OUTPUT_FILE = BASE_DIR / "database" / "found_vacancies.json"

API = "https://api.hh.ru"
HEADERS = {
    "User-Agent": "HHJobBot/0.1 (vacancy search)"
}

MIN_SALARY = 50000
PER_PAGE = 20

# Направления поиска
PROFILES = [
    "техническая поддержка",
    "системный администратор",
    "специалист технической поддержки",
    "дизайнер корпусной мебели",
    "проектировщик мебели",
    "PRO100",
    "модератор",
    "специалист по работе с данными",
    "AI специалист",
]


def get_areas():
    response = requests.get(
        f"{API}/areas",
        headers=HEADERS,
        timeout=30
    )
    response.raise_for_status()
    return response.json()


def find_area_id(tree, target):
    for area in tree:
        if area["name"].lower() == target.lower():
            return area["id"]

        result = find_area_id(area.get("areas", []), target)
        if result:
            return result

    return None


def search_vacancies(query, area_id, remote=False):
    params = {
        "text": query,
        "area": area_id,
        "salary": MIN_SALARY,
        "currency": "RUR",
        "per_page": PER_PAGE,
        "page": 0
    }

    if remote:
        params["schedule"] = "remote"

    response = requests.get(
        f"{API}/vacancies",
        params=params,
        headers=HEADERS,
        timeout=30
    )

    response.raise_for_status()
    return response.json().get("items", [])


def normalize_vacancy(item, profile, location_type):
    salary = item.get("salary") or {}
    employer = item.get("employer") or {}
    snippet = item.get("snippet") or {}

    return {
        "id": item["id"],
        "name": item["name"],
        "company": employer.get("name"),
        "salary_from": salary.get("from"),
        "salary_to": salary.get("to"),
        "salary_currency": salary.get("currency"),
        "area": (item.get("area") or {}).get("name"),
        "schedule": (item.get("schedule") or {}).get("name"),
        "experience": (item.get("experience") or {}).get("name"),
        "employment": (item.get("employment") or {}).get("name"),
        "requirement": snippet.get("requirement"),
        "responsibility": snippet.get("responsibility"),
        "published_at": item.get("published_at"),
        "url": item.get("alternate_url"),
        "profile": profile,
        "location_type": location_type,
    }


def main():
    print("Получаем список регионов HH...")

    areas = get_areas()
    nalchik_id = find_area_id(areas, "Нальчик")

    if not nalchik_id:
        raise RuntimeError("Не удалось найти регион Нальчик в HH API")

    print(f"Нальчик найден. ID: {nalchik_id}")

    results = {}

    for profile in PROFILES:
        print(f"\nИщем: {profile}")

        # Удалённая работа по России
        try:
            items = search_vacancies(profile, 113, remote=True)

            for item in items:
                vacancy = normalize_vacancy(
                    item, profile, "remote"
                )
                results[vacancy["id"]] = vacancy

            print(f"Удалённо: найдено {len(items)}")

        except requests.RequestException as error:
            print(f"Ошибка удалённого поиска: {error}")

        # Работа в Нальчике
        try:
            items = search_vacancies(profile, nalchik_id)

            for item in items:
                schedule = (item.get("schedule") or {}).get("id")

                if schedule == "remote":
                    continue

                vacancy = normalize_vacancy(
                    item, profile, "nalchik"
                )
                results[vacancy["id"]] = vacancy

            print(f"Нальчик: найдено {len(items)}")

        except requests.RequestException as error:
            print(f"Ошибка поиска в Нальчике: {error}")

    OUTPUT_FILE.parent.mkdir(exist_ok=True)

    data = {
        "checked_at": datetime.now().isoformat(),
        "total": len(results),
        "vacancies": list(results.values())
    }

    OUTPUT_FILE.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )

    print("\n" + "=" * 40)
    print(f"Всего уникальных вакансий: {len(results)}")
    print(f"Результат сохранён: {OUTPUT_FILE}")
    print("=" * 40)


if __name__ == "__main__":
    main()
