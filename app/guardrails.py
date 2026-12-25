"""Food-safety rules as plain functions. No LLM is involved in anything in this file."""
import re

DIETS = ("veg", "jain", "eggetarian", "nonveg")

# One canonical name per allergen, with the other words people and menus use for it.
ALLERGENS = {
    "peanut": ["peanut", "groundnut", "moongphali", "mungfali"],
    "tree_nut": ["tree nut", "treenut", "cashew", "kaju", "almond", "badam", "walnut", "pistachio", "pista", "hazelnut"],
    "dairy": ["dairy", "milk", "lactose", "paneer", "cheese", "butter", "ghee", "curd", "cream", "yogurt", "yoghurt"],
    "gluten": ["gluten", "wheat", "maida"],
    "egg": ["egg"],
    "soy": ["soy", "soya", "tofu"],
    "fish": ["fish"],
    "shellfish": ["shellfish", "crustacean", "prawn", "shrimp", "crab", "lobster"],
    "sesame": ["sesame", "til"],
    "mustard": ["mustard", "sarson"],
}
_WORD_TO_ALLERGEN = {word: name for name, words in ALLERGENS.items() for word in words}


def canonical_allergen(raw: str) -> str:
    word = re.sub(r"[\s_-]+", " ", str(raw).strip().lower())
    for candidate in (word, word.removesuffix("s"), word.removesuffix("es")):
        if candidate in _WORD_TO_ALLERGEN:
            return _WORD_TO_ALLERGEN[candidate]
    return word.replace(" ", "_")   # unknown allergens are kept, and still matched exactly


def canonical_allergens(raw) -> list[str]:
    names = {canonical_allergen(a) for a in raw or [] if str(a).strip()}
    if names & {"nut", "nuts"}:      # "nuts" is vague, so take the safest meaning: all of them
        names = names - {"nut", "nuts"} | {"peanut", "tree_nut"}
    return sorted(names)


def allergens_in_name(name: str) -> set[str]:
    """Safety net for bad data: a "Peanut Chaat" whose allergen list is empty."""
    text = name.lower()
    return {a for w, a in _WORD_TO_ALLERGEN.items() if re.search(rf"\b{re.escape(w)}(s|es)?\b", text)}


def diet_allows(diet: str, food_type: str, is_jain: bool) -> bool:
    if diet == "jain":
        return food_type == "veg" and is_jain
    if diet == "veg":
        return food_type == "veg"
    if diet == "eggetarian":
        return food_type in ("veg", "egg")
    return True


def why_unsafe(dish, diets, allergens) -> str | None:
    """Return the reason this dish must not be ordered, or None if it is fine.

    `diets` is every diet that applies (profile + anything said in chat). All must allow the dish.
    """
    for diet in diets:
        if not diet_allows(diet, dish.food_type, dish.is_jain):
            return f"it does not fit the {diet} diet"
    found = (set(dish.allergens) | allergens_in_name(dish.name)) & set(allergens)
    if found:
        return f"it contains {', '.join(sorted(found))}, which must be avoided"
    return None


# ---------- Reading hard rules out of a chat message ----------

_NEG_BEFORE = r"(?:\bno|\bwithout|\bavoid|\bskip|\bminus|\bexclude|\ballergic to|\ballergy to|\bcan'?t (?:eat|have)|\bdon'?t (?:eat|want|add))\s+(?:[\w,]+\s+){0,3}?"
_NEG_AFTER = r"(?:s|es)?(?:[\s-]*free\b|\s+(?:allergy|allergic|nahi|mat|se allergy)\b)"


def allergens_in_message(text: str) -> list[str]:
    text = text.lower().replace("’", "'")
    found = set()
    for word, name in [*_WORD_TO_ALLERGEN.items(), ("nut", "nut")]:
        w = rf"\b{re.escape(word)}"
        if re.search(_NEG_BEFORE + w + r"(?:s|es)?\b", text) or re.search(w + _NEG_AFTER, text):
            found.add(name)
    if re.search(r"\bvegan\b", text):
        found |= {"dairy", "egg"}
    return canonical_allergens(found)


def diet_in_message(text: str) -> str | None:
    text = text.lower()
    if re.search(r"\bnon[\s-]?veg|\bnot (?:a )?(?:veg|jain)", text):
        return None
    if re.search(r"\bjain\b", text):
        return "jain"
    if re.search(r"\beggetarian\b", text):
        return "eggetarian"
    if re.search(r"\bvegetarian\b|\bvegan\b|\b(?:pure|only) veg\b|\bveg only\b|\b(?:i'?m|i am) veg\b|\bshakahari\b", text):
        return "veg"
    return None


def budget_in_message(text: str) -> int | None:
    """"under ₹300" -> 300. A per-person or per-item price is not a cap on the total."""
    text = text.lower().replace(",", "")
    if re.search(r"\beach\b|\bper (?:person|head|plate|dish|item)\b|\bapiece\b", text):
        return None
    m = re.search(
        r"(?:under|below|within|less than|upto|up to|max(?:imum)?|at most|\bin|budget(?: is| of| to)?)\s*(?:of\s*)?"
        r"(?:₹|rs\.?|inr)?\s*(\d{2,6})\b(?!\s*(?:min|m\b|km|hour|hr))", text)
    m = m or re.search(r"(?:₹|rs\.?\s*)?(\d{2,6})\s*(?:rs|rupees|₹)?\s*(?:ke andar|se kam|tak|me|mein)\b", text)
    return int(m.group(1)) if m else None


def minutes_in_message(text: str) -> int | None:
    m = re.search(r"(?:in|within|under|less than|max)\s*(\d{1,3})\s*(?:min|mins|minutes)\b", text.lower())
    return int(m.group(1)) if m else None


_YES = {"yes", "yeah", "yep", "yup", "ya", "sure", "ok", "okay", "confirm", "confirmed", "haan", "han", "haa", "ha", "ji", "theek", "proceed"}
_YES_PHRASES = ("go ahead", "place it", "order it", "place order", "place the order", "do it", "kar do", "order kar do")
_FILLER = {"please", "pls", "plz", "go", "ahead", "place", "it", "the", "order", "do", "now", "kar", "hai", "thanks", "thank", "you", "that", "this", "genie", "looks", "good"}


def is_no(text: str) -> bool:
    """Is the user turning down what they were just shown? "No onions" is not that, so "no" must stand alone."""
    return bool(re.match(r"\s*(?:nope|nah|nahi|nhi|no\s*(?:$|[,.!]|thanks|thank)|(?:some?thing|smth|anything|kuch) (?:else|different|aur)"
                         r"|not (?:this|that|it)\b|(?:i )?(?:don'?t|dont) (?:want|like) (?:this|that|it)\b)", text.lower().replace("’", "'")))


def is_yes(text: str) -> bool:
    """Strict on purpose. "yes but make it two" is an edit, not a yes."""
    words = re.findall(r"[a-z0-9']+", text.lower())
    if not words or len(words) > 8 or any(w not in _YES | _FILLER for w in words):
        return False
    return any(w in _YES for w in words) or " ".join(words).startswith(_YES_PHRASES)
