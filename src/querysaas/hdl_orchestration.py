"""Ordered, stop-on-failure HDL pipeline orchestration."""
from __future__ import annotations
import json, re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from .hdl_package import build_hdl_package

class HdlPipelineError(RuntimeError): pass
@dataclass(frozen=True)
class HdlPipelineStep:
    name: str
    input_file: str
    object_name: str|None=None
@dataclass(frozen=True)
class HdlPipelineStepResult:
    index:int; name:str; status:str; package_path:str|None; content_id:str|None; request_id:str|None; run_directory:str; error:str|None=None
@dataclass(frozen=True)
class HdlPipelineResult:
    pipeline_name:str; status:str; run_directory:str; steps:tuple[HdlPipelineStepResult,...]

def _safe(v):return re.sub(r'[^A-Za-z0-9._-]+','_',str(v)).strip('_') or 'hdl'
def _write(path,doc):
    p=Path(path); p.write_text(json.dumps(doc,indent=2,default=str),encoding='utf-8'); json.loads(p.read_text(encoding='utf-8'))

def run_hdl_pipeline(connection,steps,*,pipeline_name='QuerySaaS HDL Pipeline',run_root=None,poll_interval=15,timeout_per_step=7200,on_event=None):
    items=[x if isinstance(x,HdlPipelineStep) else HdlPipelineStep(**dict(x)) for x in steps]
    if not items:raise HdlPipelineError('At least one ordered HDL step is required.')
    base=Path(run_root or Path.cwd()/'runs'/'hdl').expanduser().resolve()
    stamp=datetime.now().strftime('%Y%m%d_%H%M%S'); root=base/f'{_safe(pipeline_name)}_{stamp}'; root.mkdir(parents=True,exist_ok=False)
    _write(root/'pipeline_request.json',{'pipeline_name':pipeline_name,'steps':[asdict(x) for x in items]})
    results=[]
    for idx,item in enumerate(items,1):
        stepdir=root/f'{idx:02d}_{_safe(item.name)}'; stepdir.mkdir()
        package_path=stepdir/f'{idx:02d}_{_safe(item.name)}.zip'
        content_id=request_id=None
        try:
            if on_event:on_event(idx,item.name,'PACKAGING',None)
            package=build_hdl_package([item.input_file],package_path,object_names=[item.object_name] if item.object_name else None,backup_directory=stepdir/'backup',audit_path=stepdir/'package_audit.json')
            if on_event:on_event(idx,item.name,'UPLOADING',None)
            content_id,upload=connection.upload_hdl_file(package.package_path)
            _write(stepdir/'upload_response.json',upload)
            dataset=f'{pipeline_name} - {idx:02d} - {item.name}'
            if on_event:on_event(idx,item.name,'SUBMITTING',None)
            request_id,submission=connection.create_hdl_data_set(content_id,dataset)
            _write(stepdir/'submission_response.json',submission)
            if on_event:on_event(idx,item.name,'MONITORING',request_id)
            monitor=connection.monitor_hdl_data_set(request_id,poll_interval=poll_interval,timeout=timeout_per_step,on_poll=lambda s,d: on_event(idx,item.name,s,request_id) if on_event else None)
            _write(stepdir/'monitoring.json',monitor)
            _write(stepdir/'business_objects.json',connection.get_hdl_business_objects(request_id))
            _write(stepdir/'messages.json',connection.get_hdl_messages(request_id))
            _write(stepdir/'processes.json',connection.get_hdl_processes(request_id))
            if not monitor['success']:raise HdlPipelineError(f"HDL step ended with status {monitor['final_status']}")
            result=HdlPipelineStepResult(idx,item.name,'SUCCESS',package.package_path,content_id,request_id,str(stepdir))
            results.append(result); _write(stepdir/'result.json',asdict(result))
        except Exception as e:
            result=HdlPipelineStepResult(idx,item.name,'FAILED',str(package_path) if package_path.exists() else None,content_id,request_id,str(stepdir),str(e))
            results.append(result); _write(stepdir/'result.json',asdict(result))
            final=HdlPipelineResult(pipeline_name,'FAILED',str(root),tuple(results)); _write(root/'pipeline_result.json',asdict(final))
            raise HdlPipelineError(f"Ordered HDL pipeline stopped at step {idx} '{item.name}': {e}") from e
    final=HdlPipelineResult(pipeline_name,'SUCCESS',str(root),tuple(results)); _write(root/'pipeline_result.json',asdict(final)); return final

def install_hdl_orchestration_methods(cls): cls.run_hdl_pipeline=run_hdl_pipeline; return cls
