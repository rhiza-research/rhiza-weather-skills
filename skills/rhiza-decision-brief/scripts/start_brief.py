# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = [
#   "weather-skills-core>=0.4.2",
# ]
# ///
"""Copy the Rhiza Research decision-brief template and logo into a folder to fill in."""

import shutil
from pathlib import Path

from weather_skills_core import UsageError, weather_skill

# Auto-populated by the version-bump CI workflow. Do not edit manually.
_SKILL_VERSION = "0.0.1"

TEMPLATES = Path(__file__).resolve().parent.parent / "templates"
FILES = ("decision-brief.html", "rhiza_logo.png")


@weather_skill(name="rhiza-decision-brief", version=_SKILL_VERSION, output=False)
@weather_skill.argument(
    "--out-dir", default=".", help="Folder to copy into (default: the working directory)."
)
def rhiza_decision_brief(out_dir, **kwargs):
    """Copy the Rhiza Research decision-brief template and logo into a folder to fill in."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    taken = [name for name in FILES if (out / name).exists()]
    if taken:
        raise UsageError(f"{', '.join(taken)} already in {out}; pick another --out-dir.")
    for name in FILES:
        shutil.copyfile(TEMPLATES / name, out / name)
        print(out / name)


if __name__ == "__main__":
    rhiza_decision_brief()
