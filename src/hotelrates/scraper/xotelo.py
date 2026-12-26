from datetime import date, timedelta

import httpx
from loguru import logger

r = httpx.Client()

def cost(hotel_key, date):
    """Prix le plus bas, taxes comprises, tous sites confondus. 0 si aucun.
    date: datetime"""
    url_base = "https://data.xotelo.com/api/rates"
    query = {
        "hotel_key": hotel_key,
        "chk_in": date.strftime("%Y-%m-%d"),
        "chk_out": (date + timedelta(days=1)).strftime("%Y-%m-%d"),
        "currency": "EUR"
    }
    
    try:
        res = r.get(url_base, params=query, timeout=15)
        res.raise_for_status()
        data = res.json()['result']['rates']
    except httpx.HTTPStatusError as e:
        logger.error(f"Erreur HTTP {e.response.status_code} pour l'URL {e.request.url}")
        return 0
    except Exception as e:
        logger.error(f"Réponse Xotelo inexploitable pour {hotel_key}: {e!r}")
        return 0
    logger.debug(f"data: {data}")
    # Un site sans prix (rate absent ou nul) ne doit pas passer pour le moins cher.
    prices = [site['rate'] + (site.get('tax') or 0) for site in data or [] if site.get('rate')]
    return int(min(prices, default=0))


def get_price(hotel_key, start, end):
    """start: datetime
    end: datetime"""
    assert start < end
    result = []
    while start < end:
        result.append(cost(hotel_key, start))
        start += timedelta(days=1)
        logger.debug((end - start).days)
    return result

if __name__ == "__main__":
    print(cost("g187221-d584620", date.today()))
