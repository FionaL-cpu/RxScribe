"""Small hand-written vocabularies: drug -> class, conditions, and spelling variants."""

import re

# Drugs that matter for the first test patient (dapagliflozin, CKD + T2D).
# Add a line here to support another drug; nothing else needs to change.
DRUG_CLASS = {
    "dapagliflozin": "SGLT2 inhibitor",
    "empagliflozin": "SGLT2 inhibitor",
    "canagliflozin": "SGLT2 inhibitor",
    "ertugliflozin": "SGLT2 inhibitor",
    "sotagliflozin": "SGLT2 inhibitor",
    "metformin": "biguanide",
    "glipizide": "sulfonylurea",
    "gliclazide": "sulfonylurea",
    "glimepiride": "sulfonylurea",
    "glibenclamide": "sulfonylurea",
    "insulin": "insulin",
    "furosemide": "loop diuretic",
    "torsemide": "loop diuretic",
    "bumetanide": "loop diuretic",
    "lisinopril": "ACE inhibitor",
    "ramipril": "ACE inhibitor",
    "enalapril": "ACE inhibitor",
    "perindopril": "ACE inhibitor",
    "losartan": "ARB",
    "valsartan": "ARB",
    "candesartan": "ARB",
    "irbesartan": "ARB",
    "telmisartan": "ARB",
    "semaglutide": "GLP-1 RA",
    "liraglutide": "GLP-1 RA",
    "dulaglutide": "GLP-1 RA",
}

# How each class is written when a text names the class instead of a drug.
# These patterns run on normalized text (see normalize below).
CLASS_PATTERNS = {
    "SGLT2 inhibitor": r"\bsglt2\b",
    "biguanide": r"\bbiguanides?\b",
    "sulfonylurea": r"\bsul(?:f|ph)onylureas?\b|\bsus?\b(?=/| \(e\.g\.)",
    "insulin": r"\binsulin\b",
    "loop diuretic": r"\bloop diuretics?\b",
    "ACE inhibitor": r"\bacei?s?\b(?: inhibitors?)?|angiotensin.converting.enzyme inhibitors?",
    "ARB": r"\barbs?\b|angiotensin.(?:ii )?receptor blockers?|angiotensin.receptor.antagonists?",
    "GLP-1 RA": r"\bglp-?1\b",
}

CONDITION_PATTERNS = {
    "CKD": r"\bckd\b|chronic kidney disease",
    "T2D": r"\bt2dm?\b|type 2 (?:diabetes|dm)\b",
    "HF": r"heart failure|\bhfp?m?r?ef\b",
    "HTN": r"\bhypertension\b",
    "AF": r"atrial fibrillation",
    "osteoporosis": r"osteoporo",
    "COPD": r"\bcopd\b",
    "asthma": r"\basthma\b",
}


def normalize(text):
    """Map spelling variants to one form. Applied to BOTH the index and the query."""
    text = re.sub(r"\bSGLT[\s\-\u2010-\u2013]*2i?s?\b", "SGLT2", text, flags=re.I)
    # British -> American: hypoglycaemia, hyperkalaemia, haemoglobin, oedema
    text = re.sub(r"aemi", "emi", text)
    text = re.sub(r"\bhaem", "hem", text)
    text = re.sub(r"\bHaem", "Hem", text)
    text = re.sub(r"\boedema", "edema", text)
    text = re.sub(r"sulphonyl", "sulfonyl", text)
    return text


def find_tags(text):
    """Return (drugs, drug_classes, conditions) mentioned in the text."""
    text = normalize(text).lower()
    drugs = sorted(d for d in DRUG_CLASS if re.search(rf"\b{d}\b", text))
    classes = {DRUG_CLASS[d] for d in drugs}
    classes |= {c for c, p in CLASS_PATTERNS.items() if re.search(p, text)}
    conditions = sorted(c for c, p in CONDITION_PATTERNS.items() if re.search(p, text))
    return drugs, sorted(classes), conditions
