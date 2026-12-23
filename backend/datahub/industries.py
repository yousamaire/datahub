INDUSTRY_TAXONOMY = {
    "it & technology": [
        "IT services", "managed IT provider", "software development company",
        "cybersecurity firm", "cloud consulting", "IT support", "SaaS company",
        "web development agency", "network solutions", "data analytics firm"
    ],
    "healthcare & medical": [
        "medical clinic", "healthcare provider", "urgent care", "hospital",
        "outpatient center", "primary care physician", "specialty clinic",
        "diagnostic center", "physical therapy", "rehabilitation center"
    ],
    "home care & senior care": [
        "home care agency", "home health care", "in-home senior care",
        "caregiver services", "assisted living facility", "hospice care",
        "skilled nursing facility", "elder care services", "memory care"
    ],
    "dental & orthodontics": [
        "dental clinic", "dentist", "family dentistry", "cosmetic dentist",
        "orthodontist", "pediatric dentist", "oral surgery", "endodontist"
    ],
    "restaurants & food": [
        "restaurant", "cafe", "bistro", "pizzeria", "steakhouse",
        "catering company", "bakery", "fast casual restaurant", "seafood restaurant"
    ],
    "plumbing": [
        "plumber", "plumbing company", "plumbing contractor", "drain cleaning",
        "water heater repair", "emergency plumber", "commercial plumbing"
    ],
    "hvac": [
        "HVAC contractor", "air conditioning repair", "heating and cooling",
        "furnace repair", "commercial HVAC", "duct cleaning", "AC installation"
    ],
    "cleaning & janitorial": [
        "cleaning company", "commercial cleaning", "janitorial services",
        "house cleaning", "maid service", "carpet cleaning", "office cleaning"
    ],
    "construction & contractors": [
        "general contractor", "construction company", "home builder",
        "remodeling contractor", "roofing contractor", "electrical contractor",
        "commercial construction", "painting contractor", "landscaping company"
    ],
    "agencies & marketing": [
        "digital marketing agency", "SEO agency", "advertising agency",
        "staffing agency", "recruiting agency", "PR agency", "branding agency",
        "social media marketing", "insurance agency", "creative agency"
    ],
    "legal & law": [
        "law firm", "attorney", "personal injury lawyer", "business attorney",
        "family law attorney", "immigration lawyer", "estate planning attorney"
    ],
    "finance & accounting": [
        "accounting firm", "CPA firm", "tax preparation", "bookkeeping service",
        "wealth management", "financial advisor", "mortgage broker"
    ],
    "real estate & property": [
        "real estate agency", "realtor", "property management company",
        "commercial real estate", "real estate brokerage", "home inspection"
    ],
    "automotive": [
        "auto repair shop", "car dealership", "auto body shop",
        "tire shop", "mechanic", "auto detailing", "collision center"
    ],
    "retail & ecommerce": [
        "retail store", "ecommerce brand", "boutique", "furniture store",
        "electronics store", "hardware store", "wholesale distributor"
    ],
    "logistics & transportation": [
        "trucking company", "freight broker", "logistics company",
        "moving company", "warehousing", "courier service", "supply chain"
    ],
    "beauty & wellness": [
        "hair salon", "med spa", "day spa", "fitness gym",
        "chiropractor", "yoga studio", "barbershop", "wellness center"
    ],
}

def resolve_industry_categories(user_input):
    raw = user_input.strip()
    low = raw.lower()
    if low in INDUSTRY_TAXONOMY:
        return INDUSTRY_TAXONOMY[low]
    for cat_name, sub_list in INDUSTRY_TAXONOMY.items():
        if low in cat_name or any(low in s.lower() for s in sub_list):
            return list(dict.fromkeys([raw] + sub_list))
    words = [w for w in low.split() if w not in {"company", "companies", "service", "services", "business", "businesses"}]
    core = " ".join(words) if words else raw
    return list(dict.fromkeys([raw, core, f"{core} company", f"{core} services", f"{core} agency", f"{core} contractor"]))
