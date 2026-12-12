"""What a place is, and which map layer shows it. Shared by the place files, the imports and the USGS structures, so
the same fire station from several sources is one kind of thing.

A place file (tools/places/build_places.py makes them) names each place's kind with one of the keys of KINDS."""

# kind: (label, layer)
KINDS = {
    "police": ("Police", "emergency"),
    "fire": ("Fire station", "emergency"),
    "ambulance": ("Ambulance", "emergency"),
    "hospital": ("Hospital", "hospitals"),
    "urgent_care": ("Urgent care", "hospitals"),
    "clinic": ("Clinic or health center", "clinics"),
    "doctor": ("Doctor's office", "clinics"),
    "care_home": ("Nursing or care home", "clinics"),
    "pharmacy": ("Pharmacy", "pharmacies"),
    "shelter": ("Shelter", "shelters"),
    "assembly_point": ("Assembly point", "shelters"),
    "school": ("School", "schools"),
    "college": ("College or university", "schools"),
    "grocery": ("Grocery store", "groceries"),
    "convenience": ("Convenience store", "groceries"),
    "fuel": ("Fuel", "fuel"),
    "alt_fuel": ("Propane or other fuel", "fuel"),
    "ev_charging": ("EV charging", "charging"),
    "aed": ("Defibrillator (AED)", "equipment"),
    "emergency_phone": ("Emergency phone", "equipment"),
    "siren": ("Emergency siren", "equipment"),
    "lifeguard": ("Lifeguard station", "equipment"),
    "hydrant": ("Fire hydrant", "hydrants"),
    "fire_water": ("Water for fire fighting", "hydrants"),
    "library": ("Library", "community"),
    "community_center": ("Community center", "community"),
    "food_bank": ("Food bank or pantry", "community"),
    "culture": ("Museum, gallery or theater", "community"),
    "summit": ("Summit", "features"),
    "gap": ("Gap or pass", "features"),
    "falls": ("Waterfall", "features"),
    "spring": ("Spring", "features"),
    "landmark": ("Landmark", "features"),
    "gauge": ("Stream gauge", "gauges"),
    "dam_high": ("Dam: high hazard potential", "dams"),
    "dam_significant": ("Dam: significant hazard potential", "dams"),
    "dam_low": ("Dam: low hazard potential", "dams"),
    "dam_undetermined": ("Dam", "dams"),
    "power_plant": ("Power plant", "power"),
    "water": ("Drinking water", "water"),
    "town_hall": ("Town office", "government"),
    "post_office": ("Post office", "government"),
    "courthouse": ("Courthouse", "government"),
    "government": ("Government office", "government"),
    "ranger": ("Ranger station", "government"),
    "campground": ("Campground", "outdoors"),
    "hut": ("Hut or lean-to", "outdoors"),
    "trailhead": ("Trailhead", "outdoors"),
    "outdoors": ("Outdoors", "outdoors"),
    "other": ("Other", "other"),
}

# the icon each kind of place is drawn with to begin with (one emoji; an administrator can choose another, and each
# person chooses on their own device whether places are drawn as icons or as dots)
ICONS = {
    "police": "🚓", "fire": "🚒", "ambulance": "🚑", "hospital": "🏥", "urgent_care": "⛑️", "clinic": "🩺", "doctor": "🩺", "care_home": "🛏️",
    "pharmacy": "💊", "shelter": "🏠", "assembly_point": "🚩", "school": "🏫", "college": "🎓", "grocery": "🛒", "convenience": "🏪",
    "fuel": "⛽", "alt_fuel": "🔥", "ev_charging": "🔌", "aed": "💓", "emergency_phone": "📞", "siren": "📢", "lifeguard": "🛟",
    "hydrant": "🧯", "fire_water": "💦", "library": "📚", "community_center": "🤝", "food_bank": "🥫", "culture": "🎭",
    "summit": "🗻", "gap": "🌄", "falls": "🌊", "spring": "💧", "landmark": "📍", "gauge": "📏",
    "dam_high": "🧱", "dam_significant": "🧱", "dam_low": "🧱", "dam_undetermined": "🧱", "power_plant": "⚡", "water": "🚰",
    "town_hall": "🏛️", "post_office": "📮", "courthouse": "⚖️", "government": "🏢", "ranger": "🌲",
    "campground": "⛺", "hut": "🛖", "trailhead": "🥾", "outdoors": "🌳", "other": "📌",
}
# USGS feature codes with an icon of their own (the rest take their kind's)
USGS_ICONS = {82010: "🪦", 82018: "🗿", 74036: "🔒", 82040: "🧺", 82007: "🛖", 82048: "ℹ️", 83006: "🏛️"}


def default_icon(kind, fcode=None):
    return USGS_ICONS.get(fcode) or ICONS.get(kind, "")


# layer: (name, colour); "numbers" is drawn from the others: the places in NUMBER_KINDS that have a phone number
LAYERS = {
    "numbers": ("Emergency numbers", "#d62728"),
    "emergency": ("Police, fire and ambulance", "#b22222"),
    "hospitals": ("Hospitals and urgent care", "#c2185b"),
    "clinics": ("Clinics, doctors and care homes", "#e67e22"),
    "pharmacies": ("Pharmacies", "#0f8b8d"),
    "shelters": ("Shelters", "#8c564b"),
    "schools": ("Schools", "#1f6fd0"),
    "groceries": ("Groceries", "#2a8a3e"),
    "fuel": ("Fuel", "#6b6b6b"),
    "water": ("Drinking water", "#1f9fd0"),
    "government": ("Government", "#7b3fb5"),
    "outdoors": ("Outdoors", "#4f7f2a"),
    "other": ("Other places", "#7a6a55"),
    "equipment": ("Defibrillators, sirens and emergency phones", "#e4002b"),
    "hydrants": ("Fire hydrants and water points", "#d35400"),
    "charging": ("EV charging", "#27ae60"),
    "community": ("Libraries and community places", "#8e44ad"),
    "features": ("Named features: summits, passes, falls, springs", "#795548"),
    "gauges": ("Stream gauges (readings when online)", "#0277bd"),
    "dams": ("Dams (colored by hazard potential)", "#c62828"),
    "power": ("Power plants", "#212121"),
}
# kinds drawn in a colour of their own on their layer: dams by hazard potential (what a failure would cost, not the
# dam's condition)
KIND_COLORS = {"dam_high": "#c62828", "dam_significant": "#ef6c00", "dam_low": "#f2c200", "dam_undetermined": "#8a8f98"}
NUMBER_KINDS = ("police", "fire", "ambulance", "hospital", "urgent_care", "clinic")

# kinds that may be the same place under different names in different sources (a health center that one source calls a
# clinic and another a doctor's office); everything else is matched only with its own kind
FAMILY = {"ambulance": "fire", "urgent_care": "health", "hospital": "health", "clinic": "health", "doctor": "health",
          "college": "school", "convenience": "grocery", "assembly_point": "shelter", "alt_fuel": "fuel",
          "dam_high": "dam", "dam_significant": "dam", "dam_low": "dam", "dam_undetermined": "dam"}


def family(kind):
    return FAMILY.get(kind, kind)


def layer_kinds(layer):
    if layer == "numbers":
        return set(NUMBER_KINDS)
    return {k for k, (_l, lay) in KINDS.items() if lay == layer}


def kinds_to_read(layer):
    """The kinds to read for a layer: its own and the rest of their families, so a place matched across kinds is
    merged before it is shown."""
    fams = {family(k) for k in layer_kinds(layer)}
    return sorted(k for k in KINDS if family(k) in fams)


# USGS National Structures Dataset feature codes: (kind, the USGS label)
USGS = {
    80012: ("hospital", "Hospital or medical center"), 74001: ("ambulance", "Ambulance service"),
    74026: ("fire", "Fire station or EMS station"), 74034: ("police", "Police station"),
    73002: ("school", "School"), 73003: ("school", "Elementary school"), 73004: ("school", "Middle school"),
    73005: ("school", "High school"), 73006: ("college", "College or university"), 73007: ("college", "Technical or trade school"),
    78006: ("post_office", "Post office"), 83044: ("town_hall", "City or town hall"), 83011: ("courthouse", "Courthouse"),
    83006: ("government", "State capitol"), 83010: ("courthouse", "State supreme court"), 83023: ("government", "Headquarters"),
    83033: ("ranger", "Ranger station"),
    82008: ("campground", "Campground or shelter"), 82047: ("trailhead", "Trailhead"), 82007: ("outdoors", "Cabin"),
    82040: ("outdoors", "Picnic area"), 82048: ("outdoors", "Visitor or information center"),
    82010: ("other", "Cemetery"), 82018: ("other", "Historic site or point of interest"), 74036: ("other", "Prison or correctional facility"),
}


def usgs_codes(kinds):
    return sorted(c for c, (k, _l) in USGS.items() if k in kinds)


# which source's value wins when the same place comes from several: a person's own list first, then the current
# government lists, then OpenStreetMap, then the 2022 HIFLD archive, then USGS (which has no phone numbers). For the
# position, OpenStreetMap usually marks the building itself; HRSA and CMS positions are from addresses.
# Overture's places come after OpenStreetMap's (they are many, and less often checked by people); the newer government
# lists (NREL's stations, NCES schools, Statistics Canada, GNIS names, the gauges' own services, IMLS libraries, FEMA's
# shelter locations, the National Inventory of Dams, EIA's power plants) before it.
PRIORITY = {"import": 0, "hrsa": 1, "cms": 2, "nrel": 2, "nces": 2, "statcan": 2, "gnis": 2, "nws": 2, "wsc": 2, "imls": 2,
            "fema": 2, "usace": 2, "eia": 2, "osm": 3, "overture": 3.5, "hifld": 4, "usgs": 5}
WHERE_PRIORITY = {"import": 0, "osm": 1, "nrel": 1.5, "gnis": 1.5, "usgs": 2, "nces": 2.5, "hifld": 3, "statcan": 3.5, "overture": 3.6,
                  "hrsa": 4, "cms": 5, "nws": 2, "wsc": 2, "usace": 2, "eia": 2, "imls": 2.5, "fema": 3.2}


def source_family(src):
    s = str(src or "")
    for k in PRIORITY:
        if s == k or s.startswith(k + "-") or s.startswith(k + ":"):
            return k
    return "other"


US_STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California", "CO": "Colorado", "CT": "Connecticut",
    "DE": "Delaware", "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois",
    "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri", "MT": "Montana",
    "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania",
    "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah",
    "VT": "Vermont", "VA": "Virginia", "WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
    "PR": "Puerto Rico", "GU": "Guam", "VI": "U.S. Virgin Islands", "AS": "American Samoa", "MP": "Northern Mariana Islands",
}
