"""Prix du site Accor (Ibis), TVA comprise, sans taxe de séjour."""
from contextlib import contextmanager

from playwright.sync_api import sync_playwright

USES_BROWSER = True
URL = (
    "https://all.accor.com/booking/fr/accor/hotel/{key}"
    "?dateIn={night}&nights=1&compositions={adults}&stayplus=false"
)
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)


@contextmanager
def _browser_page():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            yield browser.new_page(
                user_agent=USER_AGENT, locale="fr-FR", viewport={"width": 1400, "height": 900},
            )
        finally:
            browser.close()


def _is_hot(response):
    if "api.accor.com/bff/v1/graphql" not in response.url or response.request.method != "POST":
        return False
    try:
        body = response.request.post_data_json or {}
    except Exception:
        return False
    return body.get("operationName") == "HotelPageHot"


def _public_price(offer):
    """Tarif public sans taxe de séjour, ou None si l'offre n'est pas utilisable.

    Le tarif STANDARD contient la taxe de séjour sans la détailler. La remise membre
    ne porte pas dessus : (public − membre) × 100 / percent redonne le prix hors taxe de séjour.
    """
    pricing = offer.get("pricing") or {}
    if pricing.get("currency") != "EUR":
        return None
    main, alternative = pricing.get("main") or {}, pricing.get("alternative") or {}
    categories = {tuple(main.get("categories") or []), tuple(alternative.get("categories") or [])}
    if categories != {("MEMBER_RATE",), ("STANDARD",)}:
        return None
    deductions = [item for item in pricing.get("deduction") or [] if item.get("type") == "MEMBER_RATE"]
    if len(deductions) != 1:
        return None
    percent = deductions[0].get("percent") or 0
    if percent <= 0:
        return None
    member = main["amount"] if "MEMBER_RATE" in (main.get("categories") or []) else alternative["amount"]
    public = main["amount"] if "STANDARD" in (main.get("categories") or []) else alternative["amount"]
    price = round((public - member) * 100 / percent, 2)
    if not 0.85 * public <= price <= public:
        return None
    return price


def _lowest(variables, data, night, adults):
    """Prix le plus bas parmi les offres, None sans chambre, RuntimeError si la réponse est douteuse."""
    wanted = night.isoformat()
    if str(variables.get("dateIn")) != wanted:
        raise RuntimeError(f"Accor a répondu pour {variables.get('dateIn')} au lieu de {wanted}")
    offers_block = data.get("hotelOffers")
    if not offers_block:
        raise RuntimeError("Accor n'a pas renvoyé d'offres")
    offers = ((offers_block.get("offersSelection") or {}).get("offers")) or []
    status = ((offers_block.get("availability") or {}).get("status"))
    if not offers:
        if status != "AVAILABLE":
            return None
        raise RuntimeError("Accor dit disponible sans aucune offre")
    prices = []
    for offer in offers:
        if str(offer.get("dateIn")) != wanted:
            raise RuntimeError(f"Accor a répondu pour {offer.get('dateIn')} au lieu de {wanted}")
        if ((offer.get("occupancy") or {}).get("adults")) != adults:
            continue
        price = _public_price(offer)
        if price is not None:
            prices.append(price)
    if not prices:
        raise RuntimeError("Accor a renvoyé des offres sans tarif public utilisable")
    return min(prices)


def lowest_price(key, night, adults=2):
    """Prix le plus bas, ou None si le site n'a plus de chambre."""
    with _browser_page() as page:
        with page.expect_response(_is_hot, timeout=40000) as pending:
            page.goto(URL.format(key=key, night=night.isoformat(), adults=adults), wait_until="domcontentloaded", timeout=45000)
        response = pending.value
        payload = response.json()
        variables = (response.request.post_data_json or {}).get("variables") or {}
        return _lowest(variables, payload.get("data") or {}, night, adults)
