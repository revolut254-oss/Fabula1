import json
import unittest
from pathlib import Path
import benchmark
import fabula as f
from test_fabula import response, SEARCH, SEARCH_FACTS, SEARCH_MARKERS

class BenchmarkTests(unittest.TestCase):
    def test_exact_metrics(self):
        issues,w=f.validate_response(response("search",SEARCH,SEARCH_FACTS,SEARCH_MARKERS),SEARCH)
        cases=json.loads((f.ROOT/"examples/benchmark_cases.json").read_text())
        result=benchmark.evaluate(cases[0]["expected"],issues)
        self.assertTrue(result["passed"])
        self.assertEqual(result["correct_present_fields"],5)
    def test_missing_and_extra(self):
        issues,w=f.validate_response(response("search",SEARCH,SEARCH_FACTS,SEARCH_MARKERS),SEARCH)
        partial=[{"category":"search","facts":{"relation":"husband","name":"wrong"},"markers":[]}]
        result=benchmark.evaluate(partial,issues)
        self.assertFalse(result["passed"])
        self.assertEqual(result["wrong_fields"],1)
        self.assertEqual(result["extra_fields"],3)

if __name__=="__main__":
    unittest.main()
