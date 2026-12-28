"""HDL package preparation for complete user-supplied DAT files."""
from __future__ import annotations
import hashlib, json, os, re, shutil, tempfile, zipfile
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

class HdlPackageError(ValueError): pass

@dataclass(frozen=True)
class HdlPackageMember:
    source_path: str
    source_name: str
    hdl_object: str
    oracle_file_name: str
    staged_path: str
    sha256: str

@dataclass(frozen=True)
class HdlPackageResult:
    status: str
    package_path: str
    package_sha256: str
    members: tuple[HdlPackageMember, ...]
    audit_path: str

_LINE=re.compile(r"^(?:METADATA|MERGE|DELETE|SET|COMMENT)\|([^|\r\n]+)", re.I)

def _sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''): h.update(b)
    return h.hexdigest()

def _readable(path):
    p=Path(path).expanduser().resolve()
    if not p.is_file() or p.stat().st_size==0: raise HdlPackageError(f"HDL source file is missing or empty: {p}")
    return p

def detect_hdl_object(path):
    p=_readable(path)
    text=p.read_text(encoding='utf-8-sig',errors='strict')
    components=[]
    for raw in text.splitlines():
        line=raw.strip()
        if not line or line.upper().startswith('COMMENT|'): continue
        m=_LINE.match(line)
        if m:
            c=m.group(1).strip()
            if c and c not in components: components.append(c)
    if not components: raise HdlPackageError(f"No HDL operation/component records found: {p}")
    # A complete DAT normally declares its top component first. The optional
    # object override is authoritative when a source uses child-first ordering.
    return components[0], tuple(components)

def normalize_object_name(value):
    v=str(value or '').strip()
    if not v or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*',v): raise HdlPackageError(f"Invalid HDL business object name: {value!r}")
    return v

def build_hdl_package(input_files, output_path, *, object_names=None, backup_directory=None, audit_path=None):
    sources=[_readable(x) for x in input_files]
    if not sources: raise HdlPackageError('At least one complete HDL DAT file is required.')
    if object_names is not None and len(object_names)!=len(sources): raise HdlPackageError('object_names must match input_files length.')
    output=Path(output_path).expanduser().resolve(); output.parent.mkdir(parents=True,exist_ok=True)
    backup=Path(backup_directory).expanduser().resolve() if backup_directory else output.parent/'backup'
    backup.mkdir(parents=True,exist_ok=True)
    stage=output.parent/'staging'; stage.mkdir(parents=True,exist_ok=True)
    members=[]; seen=set()
    for i,src in enumerate(sources):
        detected,components=detect_hdl_object(src)
        obj=normalize_object_name(object_names[i] if object_names else detected)
        oracle=f'{obj}.dat'; key=oracle.casefold()
        if key in seen: raise HdlPackageError(f"Multiple pipeline inputs resolved to the same package member: {oracle}. Submit them as ordered steps instead.")
        seen.add(key)
        b=backup/src.name
        shutil.copy2(src,b)
        if not b.is_file() or _sha(b)!=_sha(src): raise HdlPackageError(f"Backup verification failed: {src}")
        staged=stage/oracle; shutil.copy2(src,staged)
        if _sha(staged)!=_sha(src): raise HdlPackageError(f"Staging verification failed: {src}")
        members.append(HdlPackageMember(str(src),src.name,obj,oracle,str(staged),_sha(src)))
    fd,temp=tempfile.mkstemp(prefix=output.stem+'_',suffix='.zip',dir=output.parent); os.close(fd); temp=Path(temp)
    try:
        with zipfile.ZipFile(temp,'w',zipfile.ZIP_DEFLATED,compresslevel=9) as z:
            for m in members: z.write(m.staged_path,m.oracle_file_name)
        with zipfile.ZipFile(temp) as z:
            if z.testzip(): raise HdlPackageError('HDL ZIP CRC validation failed.')
            names=z.namelist()
            if names!=[m.oracle_file_name for m in members]: raise HdlPackageError('HDL ZIP member verification failed.')
        os.replace(temp,output)
    finally:
        if temp.exists(): temp.unlink()
    audit=Path(audit_path).expanduser().resolve() if audit_path else output.with_suffix('.audit.json')
    result=HdlPackageResult('READY_FOR_UPLOAD',str(output),_sha(output),tuple(members),str(audit))
    audit.write_text(json.dumps({**asdict(result),'generated_at':datetime.now(timezone.utc).isoformat()},indent=2),encoding='utf-8')
    json.loads(audit.read_text(encoding='utf-8'))
    return result
