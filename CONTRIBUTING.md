# Contributing to LIMA

Thank you for helping with **LIMA**, the robot peer mentor for the Luddy Living Learning Center. LIMA is a fork of the [Gigi social robot platform](https://github.com/gogordon-iu/gigi), so first decide where your change belongs:

- **Peer-mentor features** (check-ins, safety triage, the web app, the `lima` face, the pedal, LIMA tools and docs): open an issue or pull request **in this repository**, [`MaryGaney/LIMA_Project`](https://github.com/MaryGaney/LIMA_Project).
- **Gigi platform fixes** that are not specific to LIMA (Bluetooth daemon, robot image, motors, hearing, the virtual robot): contribute them **upstream** to [`gogordon-iu/gigi`](https://github.com/gogordon-iu/gigi) following its contributing guide, then merge them here from `upstream/main`.

---

## Development setup

1. **Clone the repository** (or your fork of it), and add Gigi as `upstream`:
   ```bash
   git clone https://github.com/MaryGaney/LIMA_Project.git
   cd LIMA_Project
   git remote add upstream https://github.com/gogordon-iu/gigi.git
   ```

2. **Git LFS** (speech and NPU model files):
   ```bash
   git lfs install
   git lfs pull
   ```

3. **Virtual environment and dependencies** (Python 3.10 or newer):
   ```bash
   python -m venv .venv
   source .venv/bin/activate        # Windows: .\.venv\Scripts\Activate.ps1
   python -m pip install --upgrade pip setuptools wheel
   python -m pip install -e ".[dev]"
   ```

4. **Check your setup:**
   ```bash
   python -m unittest discover -s tests -p "test_*.py"
   ```
   To see LIMA run without hardware, start `gigi virtual` and `gigi lima --virtual` (see the README).

---

## Rules for LIMA changes

These come from [CLAUDE.md](CLAUDE.md), which describes the project direction in full.

- **Stay in scope.** LIMA gives low-risk information and handles routine check-ins. Emotional support and questions without easy answers go to human Peer Mentors.
- **Keep crisis responses scripted.** Never let a language model write what LIMA says to a student in distress, and never replace the keyword triage with a model's judgement alone.
- **Transparency and privacy.** Don't add anything that records, shares, or notifies without the robot saying so first. Changes to escalation, identity, or data handling need an explicit team and LLC decision.
- **Human in the loop.** Everything LIMA logs must be reviewable by a Peer Mentor or staff member.
- **No child-oriented behavior.** LIMA is for college students. Don't bring back Gigi's children's activities or prompts as mentor behavior.
- **Never commit data or secrets:**
  - student data (`data/lima/`)
  - robot settings (`data/settings/`)
  - recordings, logs, or credentials
  - Piper voice models (`Resources/piper/`)
  - per-robot motor calibration (`motorData_calibrated.json`)
  - large videos (host them elsewhere and link them)
- **Use fictional names** in tests, presets, and examples, and a temporary `MentorStore(path)` in tests.
- **Hardware safety.** Never bypass the motor calibration lockout or use another robot's calibration. A new hardware-facing method used by activities must also exist on the matching `gigi.virtual` stand-in.
- **Record every change** in [CHANGELOG.md](CHANGELOG.md) under **Unreleased**: what changed, why, the files touched, how it was validated, and known gaps.

---

## Testing

Before opening a pull request:

1. Run the tests:
   ```bash
   python -m unittest discover -s tests -p "test_*.py" -v
   ```
2. Add unit tests under `tests/` for new behavior. Prefer mocked robot I/O or the virtual bridge over tests that need devices or network services.
3. Lint new or changed code. The older code is not clean against every rule, so check real errors at minimum and don't add new findings:
   ```bash
   ruff check --select F,E9,B src/ tests/
   ```
4. Say how you validated the change: unit, integration, virtual (simulated), or physical (on the robot). The virtual robot and no-op hardware calls are not physical validation.

---

## Submitting a pull request

1. Create a branch: `git checkout -b feature/your-feature-name`.
2. Keep commits focused, with clear messages.
3. Push to your fork and open a pull request against `main` in this repository.
4. In the description, summarize what changed, which design principles it touches (scope, hand-off, transparency, privacy), and how you tested it.

Merging from upstream Gigi: the children's activities were removed in this fork, so upstream merges show modify/delete conflicts for them. Resolve those by keeping them deleted.

---

## License

LIMA and Gigi are licensed under the [Apache License 2.0](LICENSE). By contributing, you agree that your contributions are licensed under it. See [NOTICE](NOTICE) for attribution.
