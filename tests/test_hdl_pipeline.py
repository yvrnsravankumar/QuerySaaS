from pathlib import Path
from querysaas.hdl_package import build_hdl_package,detect_hdl_object

def test_complete_worker_file_is_renamed_and_zipped(tmp_path):
    source=tmp_path/'employee_creation.txt'
    source.write_text('METADATA|Worker|PersonNumber|StartDate\nMERGE|Worker|100|2026/01/01\nMETADATA|PersonName|PersonNumber|FirstName\nMERGE|PersonName|100|A\n',encoding='utf-8')
    obj,components=detect_hdl_object(source)
    assert obj=='Worker' and 'PersonName' in components
    result=build_hdl_package([source],tmp_path/'step.zip')
    assert Path(result.package_path).is_file()
    assert result.members[0].oracle_file_name=='Worker.dat'
    assert Path(result.audit_path).is_file()
