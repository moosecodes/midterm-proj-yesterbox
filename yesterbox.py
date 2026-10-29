"""Single entry point for all Yesterbox Gmail workflows.

Run:
    python yesterbox.py
    python yesterbox.py --mode single
    python yesterbox.py --mode batch
    python yesterbox.py --mode preview
    python yesterbox.py --mode executive
    python yesterbox.py --mode deadline
    python yesterbox.py --mode final

Report and preview modes read Gmail and may call OpenAI, but never save drafts.
Single and batch modes save Gmail drafts only after explicit user confirmation.
No mode invokes a Gmail send endpoint.
"""

import argparse
import importlib


# Existing modes keep their names and numbers so scripts and habits still work.
WORKFLOWS = {
    "single": ("Review inbox and draft a reply to one email", "gmail_drafts"),
    "batch": ("Review multiple AI replies and approve individual drafts", "yesterbox_batch_review"),
    "preview": ("Preview proposed AI replies without saving drafts", "yesterbox_batch_preview"),
    "executive": ("Executive inbox report and priority overview", "yesterbox_executive_report"),
    "deadline": ("Deadline and date review", "yesterbox_deadline_report"),
    "final": ("Final summary and recommendations", "yesterbox_final_report"),
}
READ_ONLY_MODES = {"preview", "executive", "deadline", "final"}
REPORTS_WITH_ARGPARSE = {"executive", "final"}


def select_workflow():
    """Prompt for one workflow. Return None on exit or invalid input."""
    print("\n=== YESTERBOX GMAIL ===")
    print("1. SINGLE    - Review all recent emails; draft one reply")
    print("2. BATCH     - Review and confirm multiple Gmail drafts")
    print("3. PREVIEW   - Generate read-only batch reply previews")
    print("4. EXECUTIVE - Executive inbox report")
    print("5. DEADLINE  - Deadline and date analysis")
    print("6. FINAL     - Final summary and recommendations")
    print("0. EXIT")

    try:
        selection = input("\nSelect an option (0-6): ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print("\nCancelled. No workflow started.")
        return None

    choices = {
        "1": "single", "2": "batch", "3": "preview",
        "4": "executive", "5": "deadline", "6": "final",
        "0": None, "": None,
    }
    if selection not in choices:
        print("Invalid selection. Nothing was run.")
        return None
    return choices[selection]


def run_workflow(mode):
    """Import only the chosen module, then run its public main() function."""
    label, module_name = WORKFLOWS[mode]
    print(f"\nRunning: {label}")
    if mode in READ_ONLY_MODES:
        print("Read-only Gmail workflow: no drafts created or messages sent.")
    else:
        print("Gmail drafts require explicit confirmation; nothing is sent.")

    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        if exc.name != module_name:
            # A dependency *inside* an existing module is missing; preserve
            # its actual traceback rather than incorrectly blaming the mode.
            raise
        print(f"Missing workflow file: {module_name}.py")
        print("Install that file in the same directory as yesterbox.py.")
        return False

    # These report entry points parse their own command-line arguments.
    # Passing [] stops them from trying to parse the launcher's --mode flag.
    if mode in REPORTS_WITH_ARGPARSE:
        module.main([])
    else:
        module.main()
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Run Yesterbox Gmail: draft review or read-only reporting."
    )
    parser.add_argument(
        "--mode", choices=tuple(WORKFLOWS),
        help="Run one workflow without opening the selection menu.",
    )
    args = parser.parse_args(argv)

    mode = args.mode if args.mode else select_workflow()
    if mode is None:
        print("Exiting Yesterbox. No drafts created by the launcher.")
        return
    run_workflow(mode)


if __name__ == "__main__":
    main()
