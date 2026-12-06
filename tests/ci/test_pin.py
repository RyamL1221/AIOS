"""scripts/ci/pin.py: the pin files CI reads (docs/CI.md, "Pins")."""
import pytest

from scripts.ci.pin import TARGETS, check, owner_name, parse

SHA = "4c419e41ac5c1f2ab71621d9740ebcd3b643d941"


@pytest.mark.parametrize("url", [
    "https://github.com/RyamL1221/Cerebrum",
    "https://github.com/RyamL1221/Cerebrum.git",
    "git@github.com:RyamL1221/Cerebrum.git",
])
def test_owner_name_reads_any_github_remote(url):
    assert owner_name(url) == "RyamL1221/Cerebrum"


def test_a_pin_file_is_two_key_value_lines(tmp_path):
    path = tmp_path / "cerebrum-pin"
    path.write_text("CEREBRUM_REPOSITORY=RyamL1221/Cerebrum\n"
                    f"CEREBRUM_REF={SHA}\n")
    assert parse(path)["CEREBRUM_REF"] == SHA
    check(path, "CEREBRUM")


@pytest.mark.parametrize("text", [
    "# a comment\nCEREBRUM_REPOSITORY=a/b\nCEREBRUM_REF=" + SHA + "\n",
    "CEREBRUM_REPOSITORY=a/b\nCEREBRUM_REF=main\n",
    "CEREBRUM_REF=" + SHA + "\n",
])
def test_a_malformed_pin_is_refused(tmp_path, text):
    path = tmp_path / "pin"
    path.write_text(text)
    with pytest.raises(ValueError):
        check(path, "CEREBRUM")


def test_the_committed_pin_is_well_formed():
    _, path, prefix = TARGETS["cerebrum"]
    check(path, prefix)
