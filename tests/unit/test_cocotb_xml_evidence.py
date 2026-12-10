"""Cocotb XML validation must not trust an empty, failed or mismatched suite."""

from pathlib import Path
import sys
import xml.etree.ElementTree as ET

import pytest

from tests.conftest import REPO_ROOT

sys.path.insert(0, str(REPO_ROOT / "scripts"))
from verify_evidence import validate_cocotb_xml


@pytest.mark.parametrize("mutation", ["none", "failure", "error", "skipped", "empty",
                                      "wrong-seed", "wrong-file", "wrong-module", "duplicate"])
def test_seed_xml_contract(tmp_path, mutation):
    module = tmp_path / "test_dut.py"
    module.write_text("# test\n")
    xml = tmp_path / "results.xml"
    root = ET.Element("testsuites")
    suite = ET.SubElement(root, "testsuite", tests="1", failures="0", errors="0", skipped="0")
    case = ET.SubElement(suite, "testcase", classname="test_dut", name="check")
    properties = ET.SubElement(case, "properties")
    ET.SubElement(properties, "property", name="cocotb", value="True")
    seed = ET.SubElement(properties, "property", name="random_seed", value="42")
    file = ET.SubElement(properties, "property", name="file", value=str(module.resolve()))
    if mutation in ("failure", "error", "skipped"):
        ET.SubElement(case, mutation)
    elif mutation == "empty":
        suite.remove(case)
        suite.set("tests", "0")
    elif mutation == "wrong-seed":
        seed.set("value", "43")
    elif mutation == "wrong-file":
        file.set("value", str(tmp_path / "other.py"))
    elif mutation == "wrong-module":
        case.set("classname", "other")
    elif mutation == "duplicate":
        suite.append(case)
        suite.set("tests", "2")
    ET.ElementTree(root).write(xml)
    if mutation == "none":
        assert validate_cocotb_xml(xml, "42", {"test_dut": str(module.resolve())}) == 1
    else:
        with pytest.raises(ValueError):
            validate_cocotb_xml(xml, "42", {"test_dut": str(module.resolve())})
