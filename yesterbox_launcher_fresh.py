"""Unified, on-demand entry point for Yesterbox Gmail.

This launcher offers the existing single-email review, batch review, and
read-only batch preview workflows without changing their behavior.

No Gmail sending endpoint is invoked here. The batch and single-email modules
require explicit user confirmation before saving a Gmail draft.

Run:
    python yesterbox.py
    python yesterbox.py --mode single
    python yesterbox.py --mode batch
    python yesterbox.py --mode preview
"""

import argparse
import importlib


WORKFLOWS = {
    "single": ("Review inbox and draft a reply to one email", "gmail_drafts"),
    "batch": ("Review multiple AI replies and approve individual drafts", "yesterbox_batch_review"),
    "preview": ("Preview proposed AI replies without saving anything", "yesterbox_batch_preview"),
}


def select_workflow():
    """Ask the user to choose one workflow; return None to exit."""
    print("\n=== YESTERBOX GMAIL ===")
    print("1. SINGLE  - Review all recent emails; draft one reply")
    print("2. BATCH   - Review and confirm multiple Gmail drafts")
    print("3. PREVIEW - Generate read-only batch reply previews")
    print("0. EXIT")

    try:
        selection = input("\nSelect an option (0-3): ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print("\nCancelled. No workflow started.")
        return None

    options = {"1": "single", "2": "batch", "3": "preview", "0": None, "": None}
    if selection not in options:
        print("Invalid selection. Nothing was run.")
        return None
    return options[selection]


def run_workflow(mode):
    """Import the selected workflow only when needed, then invoke its main()."""
    label, module_name = WORKFLOWS[mode]
    print(f"\nRunning: {label}")
    if mode == "preview":
        print("Read-only mode: this workflow will not create Gmail drafts.")
    else:
        print("Gmail drafts require explicit confirmation; nothing is sent.")

    module = importlib.import_module(module_name)
    module.main()


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Run Yesterbox Gmail in single, batch, or preview mode."
    )
    parser.add_argument(
        "--mode", choices=tuple(WORKFLOWS),
        help="Skip the selection menu and run the specified workflow.",
    )
    args = parser.parse_args(argv)

    mode = args.mode if args.mode else select_workflow()
    if mode is None:
        print("Exiting Yesterbox. No drafts created by the launcher.")
        return

    run_workflow(mode)


if __name__ == "__main__":
    main()
