"""Patient numbers turned into the words the literature actually uses.

A guideline never writes "eGFR 38". It writes "eGFR 30-44", "stage 3b", or
"moderate renal impairment". So a query built from the raw number matches
nothing: BM25 looks for the token "38", and the embedding of a bare number
carries almost no clinical meaning.

These functions are the mapping layer between one patient's measurement and the
vocabulary of the corpus. They are deliberately plain data: no model, no API,
nothing that can drift. Each returns a string to paste into a query, or "" when
the value says nothing worth searching for.

The bands follow the thresholds the corpus itself uses (KDIGO G-stages for eGFR,
the usual 3.5-5.0 mmol/L reference range for potassium). They are retrieval
hints, not clinical judgments: nothing here decides a dose.
"""

# (low, high, words) with both ends included. Order matters only for reading.
EGFR_BANDS = [
    (90, 1000, "normal kidney function eGFR 90 or above"),
    (60, 89, "mildly reduced kidney function eGFR 60-89 stage 2"),
    (45, 59, "eGFR 45-59 stage 3a mild to moderate renal impairment"),
    (30, 44, "eGFR 30-44 stage 3b moderate renal impairment"),
    (20, 29, "eGFR 20-29 stage 4 severe renal impairment"),
    (15, 19, "eGFR 15-19 advanced chronic kidney disease"),
    (0, 14, "eGFR below 15 stage 5 kidney failure dialysis"),
]


def egfr(value):
    """Stage and wording for one eGFR, in mL/min/1.73 m2."""
    if value is None:
        return ""
    for low, high, words in EGFR_BANDS:
        if low <= value <= high:
            return words
    return ""


def potassium(value):
    """Wording for one serum potassium, in mmol/L."""
    if value is None:
        return ""
    if value >= 6.0:
        return "severe hyperkalemia potassium above 6.0"
    if value >= 5.5:
        return "hyperkalemia elevated serum potassium"
    if value >= 5.0:
        return "serum potassium at the upper limit of normal"
    if value < 3.5:
        return "hypokalemia low serum potassium"
    return ""  # a normal potassium is not worth a query of its own


def age(value):
    """Only the ends of the range change what the literature says."""
    if value is None:
        return ""
    if value >= 75:
        return "older adults elderly frail patients"
    if value < 18:
        return "children and adolescents paediatric"
    return ""


# Weight has no band on purpose. It changes a dose by calculation, not by
# matching a phrase, and the corpus almost never states a weight range. It stays
# in the patient record for the model to use, and out of the queries.
