import copy
import json

from django.test import SimpleTestCase

from careplan.llm.schema import CarePlanValidationError, validate_care_plan

VALID = {
    "problems": [{"description": "Type 2 diabetes with CKD stage 3", "evidence": "eGFR 38"}],
    "goals": [
        {"description": "Improve glycemic control", "target": "HbA1c < 7%", "timeframe": None}
    ],
    "interventions": [
        {"action": "Counsel on sick-day rules", "rationale": None, "frequency": None}
    ],
    "monitoring_plan": [
        {
            "parameter": "Serum potassium",
            "frequency": None,
            "threshold": "> 5.5 mmol/L",
            "rationale": None,
        }
    ],
    "patient_summary": {"overview": "Starting dapagliflozin for kidney protection."},
}


class ValidateCarePlanTests(SimpleTestCase):
    def setUp(self):
        self.data = copy.deepcopy(VALID)

    def errors(self, raw=None):
        """Validate, expect failure, and return {field: FieldError}."""
        with self.assertRaises(CarePlanValidationError) as caught:
            validate_care_plan(self.data if raw is None else raw)
        return {error.field: error for error in caught.exception.errors}

    def test_valid_plan_as_text_and_as_dict(self):
        self.assertEqual(validate_care_plan(json.dumps(VALID)).model_dump(), VALID)
        self.assertEqual(validate_care_plan(VALID).model_dump(), VALID)

    def test_code_fence_is_removed(self):
        plan = validate_care_plan(f"```json\n{json.dumps(VALID, indent=2)}\n```\n")
        self.assertEqual(plan.model_dump(), VALID)

    # Missing fields

    def test_each_missing_section_is_an_error(self):
        for section in VALID:
            with self.subTest(section):
                data = {k: v for k, v in VALID.items() if k != section}
                errors = self.errors(data)
                self.assertEqual(list(errors), [section])
                self.assertEqual(errors[section].code, "missing")

    def test_missing_nested_field_names_the_list_position(self):
        self.data["goals"].append({"target": "< 130/80", "timeframe": None})
        self.assertEqual(self.errors()["goals[1].description"].code, "missing")

    def test_value_may_be_null_but_not_absent(self):
        self.data["goals"][0]["target"] = None
        self.assertIsNone(validate_care_plan(self.data).goals[0].target)
        del self.data["goals"][0]["target"]
        self.assertEqual(self.errors()["goals[0].target"].code, "missing")

    def test_empty_section_and_blank_text_are_errors(self):
        self.data["problems"] = []
        self.data["interventions"][0]["action"] = "   "
        self.assertEqual(set(self.errors()), {"problems", "interventions[0].action"})

    # Type conversion

    def test_number_becomes_text(self):
        self.data["goals"][0]["target"] = 7
        for raw in (self.data, json.dumps(self.data)):
            self.assertEqual(validate_care_plan(raw).goals[0].target, "7")

    def test_other_types_are_not_converted_to_text(self):
        for value in (True, ["7"], {"value": 7}):
            with self.subTest(value):
                self.data["goals"][0]["target"] = value
                self.assertEqual(self.errors()["goals[0].target"].received, value)

    def test_patient_values_are_not_accepted_from_the_llm(self):
        self.data["patient_summary"]["egfr"] = 58
        self.assertEqual(self.errors()["patient_summary.egfr"].code, "extra_forbidden")

    # Error reporting

    def test_all_errors_are_reported_together(self):
        del self.data["goals"]
        self.data["problems"][0]["description"] = ["CKD"]
        self.data["follow_up"] = ["Call in two weeks"]
        with self.assertRaises(CarePlanValidationError) as caught:
            validate_care_plan(self.data)
        fields = {error.field for error in caught.exception.errors}
        self.assertEqual(fields, {"goals", "problems[0].description", "follow_up"})
        self.assertIn("problems[0].description: ", str(caught.exception))
        self.assertIn("['CKD']", str(caught.exception))

    def test_broken_json_is_an_error(self):
        for raw in (json.dumps(VALID)[:80], "Here is the care plan:", ""):
            with self.subTest(raw):
                self.assertTrue(self.errors(raw))
        self.assertEqual(self.errors(json.dumps(VALID)[:80])["(root)"].code, "json_invalid")
