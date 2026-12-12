"""Fixed NSE/AMFI classification tree, used to fill gaps in screener.in breadcrumbs.

screener.in shows the 4-tier breadcrumb  Broad Sector › Sector › Broad Industry › Industry,
but for ~8% of companies (TECHM, ASHOKLEY, ...) the page carries only the bottom two links.
The tree itself is fixed: every Broad Industry belongs to exactly one (Broad Sector, Sector)
pair (verified 2026-12-08 on 2,400 fully-labelled stocks: 58 broad industries, 0 conflicts).
So the missing top tiers are filled from this table. Nothing is guessed per stock except the
explicit SYMBOL_OVERRIDES below.
"""

# Broad Industry -> (Broad Sector, Sector)
PARENT = {
    "Chemicals & Petrochemicals": ("Commodities", "Chemicals"),
    "Fertilizers & Agrochemicals": ("Commodities", "Chemicals"),
    "Cement & Cement Products": ("Commodities", "Construction Materials"),
    "Other Construction Materials": ("Commodities", "Construction Materials"),
    "Paper, Forest & Jute Products": ("Commodities", "Forest Materials"),
    "Diversified Metals": ("Commodities", "Metals & Mining"),
    "Ferrous Metals": ("Commodities", "Metals & Mining"),
    "Metals & Minerals Trading": ("Commodities", "Metals & Mining"),
    "Minerals & Mining": ("Commodities", "Metals & Mining"),
    "Non - Ferrous Metals": ("Commodities", "Metals & Mining"),
    "Auto Components": ("Consumer Discretionary", "Automobile and Auto Components"),
    "Automobiles": ("Consumer Discretionary", "Automobile and Auto Components"),
    "Consumer Durables": ("Consumer Discretionary", "Consumer Durables"),
    "Leisure Services": ("Consumer Discretionary", "Consumer Services"),
    "Other Consumer Services": ("Consumer Discretionary", "Consumer Services"),
    "Retailing": ("Consumer Discretionary", "Consumer Services"),
    "Entertainment": ("Consumer Discretionary", "Media, Entertainment & Publication"),
    "Media": ("Consumer Discretionary", "Media, Entertainment & Publication"),
    "Printing & Publication": ("Consumer Discretionary", "Media, Entertainment & Publication"),
    "Realty": ("Consumer Discretionary", "Realty"),
    "Textiles & Apparels": ("Consumer Discretionary", "Textiles"),
    "Diversified": ("Diversified", "Diversified"),
    "Consumable Fuels": ("Energy", "Oil, Gas & Consumable Fuels"),
    "Gas": ("Energy", "Oil, Gas & Consumable Fuels"),
    "Oil": ("Energy", "Oil, Gas & Consumable Fuels"),
    "Petroleum Products": ("Energy", "Oil, Gas & Consumable Fuels"),
    "Agricultural Food & other Products": ("Fast Moving Consumer Goods", "Fast Moving Consumer Goods"),
    "Beverages": ("Fast Moving Consumer Goods", "Fast Moving Consumer Goods"),
    "Cigarettes & Tobacco Products": ("Fast Moving Consumer Goods", "Fast Moving Consumer Goods"),
    "Diversified FMCG": ("Fast Moving Consumer Goods", "Fast Moving Consumer Goods"),
    "Food Products": ("Fast Moving Consumer Goods", "Fast Moving Consumer Goods"),
    "Household Products": ("Fast Moving Consumer Goods", "Fast Moving Consumer Goods"),
    "Personal Products": ("Fast Moving Consumer Goods", "Fast Moving Consumer Goods"),
    "Banks": ("Financial Services", "Financial Services"),
    "Capital Markets": ("Financial Services", "Financial Services"),
    "Finance": ("Financial Services", "Financial Services"),
    "Financial Technology (Fintech)": ("Financial Services", "Financial Services"),
    "Insurance": ("Financial Services", "Financial Services"),
    "Healthcare Equipment & Supplies": ("Healthcare", "Healthcare"),
    "Healthcare Services": ("Healthcare", "Healthcare"),
    "Pharmaceuticals & Biotechnology": ("Healthcare", "Healthcare"),
    "Aerospace & Defense": ("Industrials", "Capital Goods"),
    "Agricultural, Commercial & Construction Vehicles": ("Industrials", "Capital Goods"),
    "Electrical Equipment": ("Industrials", "Capital Goods"),
    "Industrial Manufacturing": ("Industrials", "Capital Goods"),
    "Industrial Products": ("Industrials", "Capital Goods"),
    "Construction": ("Industrials", "Construction"),
    "IT - Hardware": ("Information Technology", "Information Technology"),
    "IT - Services": ("Information Technology", "Information Technology"),
    "IT - Software": ("Information Technology", "Information Technology"),
    "Commercial Services & Supplies": ("Services", "Services"),
    "Engineering Services": ("Services", "Services"),
    "Transport Infrastructure": ("Services", "Services"),
    "Transport Services": ("Services", "Services"),
    "Telecom -  Equipment & Accessories": ("Telecommunication", "Telecommunication"),
    "Telecom - Services": ("Telecommunication", "Telecommunication"),
    "Power": ("Utilities", "Power"),
    "Other Utilities": ("Utilities", "Utilities"),
}

# Stocks whose screener.in page has NO breadcrumb at all — classified by hand.
SYMBOL_OVERRIDES = {
    # Bombay Coated & Special Steels: steel service centre — slits/cuts/embosses bought-in coils
    # for OEMs, does not make steel (screener About + RHP). Moneycontrol/Groww only say
    # "Metals & Mining › Iron & Steel" (2 tiers); in the 4-tier tree a processor = Iron & Steel Products.
    "BCSSL": ("Industrials", "Capital Goods", "Industrial Products", "Iron & Steel Products"),
}

TIERS = ("broad_sector", "sector", "broad_industry", "industry")


def fill(s):
    """Fill blank tiers in a screener_sectors frame (string cols, '' = blank). Returns a copy."""
    s = s.copy()
    for sym, vals in SYMBOL_OVERRIDES.items():
        m = (s["symbol"] == sym) & (s["broad_industry"] == "")
        for c, v in zip(TIERS, vals):
            s.loc[m, c] = v
    # fixed table first, then any broad industry the table doesn't know yet: learn from peers
    learned = (s[(s["sector"] != "") & (s["broad_industry"] != "")]
               .groupby("broad_industry")[["broad_sector", "sector"]].first())
    parent = {**{k: tuple(v) for k, v in learned.iterrows()}, **PARENT}
    gap = (s["sector"] == "") & s["broad_industry"].isin(list(parent))
    s.loc[gap, "broad_sector"] = s.loc[gap, "broad_industry"].map(lambda b: parent[b][0])
    s.loc[gap, "sector"] = s.loc[gap, "broad_industry"].map(lambda b: parent[b][1])
    return s
