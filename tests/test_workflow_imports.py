
"""Smoke tests for workflow module imports."""

import importlib
import unittest


WORKFLOW_MODULES = [
    "gmail_fetch",
    "gmail_drafts",
    "yesterbox_batch_review",
    "yesterbox_batch_preview",
    "yesterbox_executive_report",
    "yesterbox_deadline_report",
    "yesterbox_final_report",
]


class WorkflowImportTests(unittest.TestCase):

    def test_workflow_modules_import(self):
        for module_name in WORKFLOW_MODULES:
            with self.subTest(module=module_name):
                module = importlib.import_module(module_name)
                self.assertIsNotNone(module)


if __name__ == "__main__":
    unittest.main()
