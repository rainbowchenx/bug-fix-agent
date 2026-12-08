# 保全、仓根和 Skill 专项复现附录

配套[审核报告](2026-12-08-handoff-recovery-skills-review.md)。适用 c815de0。在仓根使用项目已安装开发依赖和 SDK 的 Python 运行下列代码块。每块使用独立进程，避免 SDK 替身或环境变量互相影响。脚本只在临时目录创建样本，不访问业务仓。输出描述当前行为，修复后应改为报告所列断言。子进程故意以 67 退出是 S1 的故障注入。

专项回归在 Bash 下的命令如下，Windows 虚拟环境可将 python 替换为 .venv/Scripts/python.exe。

```bash
python -m pytest -q -rs tests/platform/test_{analyze_sdk,cartography_sdk,fix_sdk,repair_skills,analyze_skill_inject,cartography_skill_inject,codegraph,investigation_batches,analysis_snapshots,turn_budget_shared,sdk_billing}.py -k "not test_init_creates_index"
```

## S1、S2 · 中断与正常撞顶的差异

```python
import os,sys,tempfile,subprocess,json
from pathlib import Path
child=r"""
import os,sys,json,pytest
from pathlib import Path
from tests.platform.test_analyze_sdk import _install_fake_sdk,_sdk_ticket,_sdk_routed
from bugfix_platform.sdk.analyze import AnalyzeRequest,run_claude_analyze
from bugfix_platform.sdk.turn_budget import TicketTurnBudget
from claude_agent_sdk import AssistantMessage,TextBlock,ResultMessage
os.environ.update(ANTHROPIC_API_KEY='test-key',BUGFIX_TRACE='off')
root=Path(sys.argv[1])
async def query(*,prompt,options):
 for i in (1,2):
  s=json.dumps({'rootCause':{'summary':'PROBE_VISIBLE_EVIDENCE_'+str(i),'ruledOut':['discarded'+str(i)],'openQuestions':['gap'+str(i)]}})
  yield AssistantMessage(content=[TextBlock(text=s)],model='stub')
 if sys.argv[2]=='exit': os._exit(67)
 yield ResultMessage(subtype='error_max_turns',duration_ms=1,duration_api_ms=1,is_error=True,num_turns=2,session_id='stub')
_install_fake_sdk(pytest.MonkeyPatch(),dict,query,ResultMessage)
r=run_claude_analyze(AnalyzeRequest(str(root),_sdk_ticket(),_sdk_routed(),artifact_dir=str(root/'out'),max_turns=2,turn_budget=TicketTurnBudget(configured_limit=2)))
print(r.source,r.payload.get('rootCause'),r.detail)
"""
with tempfile.TemporaryDirectory() as td:
 for mode in ['exit','limit']:
  root=Path(td)/mode;root.mkdir()
  run=subprocess.run([sys.executable,'-X','utf8','-c',child,str(root),mode])
  print(mode,run.returncode,[(p.name,b'PROBE_VISIBLE_EVIDENCE_1' in p.read_bytes()) for p in root.rglob('*') if p.is_file()])
```

## S1 · 默认摘要日志缺少长消息末尾

```python
import os,sys,tempfile,subprocess,json
from pathlib import Path
child=r"""
import os,sys,json,pytest
from pathlib import Path
from tests.platform.test_analyze_sdk import _install_fake_sdk,_sdk_ticket,_sdk_routed
from bugfix_platform.sdk.analyze import AnalyzeRequest,run_claude_analyze
from bugfix_platform.sdk.turn_budget import TicketTurnBudget
from claude_agent_sdk import AssistantMessage,TextBlock,ResultMessage
os.environ.update(ANTHROPIC_API_KEY='test-key',BUGFIX_TRACE='summary')
root=Path(sys.argv[1])
async def query(*,prompt,options):
 for i in (1,2):
  s=json.dumps({'rootCause':{'summary':'PROBE_VISIBLE_EVIDENCE_'+str(i)+('x'*12000)+'TAIL_MARKER','ruledOut':['discarded'+str(i)],'openQuestions':['gap'+str(i)]}})
  yield AssistantMessage(content=[TextBlock(text=s)],model='stub')
 if sys.argv[2]=='exit': os._exit(67)
 yield ResultMessage(subtype='error_max_turns',duration_ms=1,duration_api_ms=1,is_error=True,num_turns=2,session_id='stub')
_install_fake_sdk(pytest.MonkeyPatch(),dict,query,ResultMessage)
r=run_claude_analyze(AnalyzeRequest(str(root),_sdk_ticket(),_sdk_routed(),artifact_dir=str(root/'out'),max_turns=2,turn_budget=TicketTurnBudget(configured_limit=2)))
print(r.source,r.payload.get('rootCause'),r.detail)
"""
with tempfile.TemporaryDirectory() as td:
 for mode in ['exit']:
  root=Path(td)/mode;root.mkdir()
  run=subprocess.run([sys.executable,'-X','utf8','-c',child,str(root),mode])
  print(mode,run.returncode,[(p.name,b'TAIL_MARKER' in p.read_bytes()) for p in root.rglob('*') if p.is_file()])
```

## S4 · Agent2 收到有效片段后断流

```python
import tempfile,os,json,pytest
from pathlib import Path
from tests.platform.test_cartography_sdk import _batch,_knowledge_with_matches,_install_fake_sdk
from claude_agent_sdk import AssistantMessage,TextBlock,ClaudeAgentOptions,ResultMessage
from bugfix_platform.sdk.cartography import CartographyRequest
from bugfix_platform.agents.cartographer.handoff import run_claude_cartography
os.environ.update(ANTHROPIC_API_KEY='test-key',BUGFIX_TRACE='off')
with tempfile.TemporaryDirectory() as td:
 w=Path(td);b=_batch();d=b.tickets[0].defectId
 base=_knowledge_with_matches(w,[dict(defectId=d,confidence='low')])
 payload=dict(partial=True,defectCodeMatches=[dict(defectId=d,confidence='low',openQuestions=['UNIQUE_HANDOFF_MARKER'])])
 async def query(*,prompt,options):
  yield AssistantMessage(content=[TextBlock(text=json.dumps(payload))],model='stub')
  raise ConnectionError('offline disconnect')
 _install_fake_sdk(pytest.MonkeyPatch(),ClaudeAgentOptions,query,ResultMessage)
 r=run_claude_cartography(CartographyRequest(str(w),b,base,artifact_dir=w/'out'))
 print(r.source,r.stop_reason,r.accepted_ids,'in knowledge', 'UNIQUE_HANDOFF_MARKER' in r.knowledge.model_dump_json(),[(m.defectId,m.investigationRetryable) for m in r.knowledge.defectCodeMatches])
 print('marker files',[p.name for p in w.rglob('*') if p.is_file() and b'UNIQUE_HANDOFF_MARKER' in p.read_bytes()])
```

## S3、S5、S11 · 收尾余量、多票对象、指定 Skill 未读取

```python
from pathlib import Path
import os,json,tempfile,pytest
from tests.platform.test_analyze_sdk import _install_fake_sdk,_sdk_ticket,_sdk_routed
from bugfix_platform.sdk.analyze import AnalyzeRequest,run_claude_analyze
from bugfix_platform.sdk.turn_budget import TicketTurnBudget
from bugfix_platform.sdk.skill_inject import load_repair_skill
from claude_agent_sdk import ClaudeAgentOptions,ResultMessage
from bugfix_platform.sdk.match_payload import find_business_envelope
print('multi',find_business_envelope(structured=None,texts=[json.dumps({'defectCodeMatches':[{'defectId':i}]}) for i in ['D1','D2']]))
os.environ.update(ANTHROPIC_API_KEY='test-key',BUGFIX_TRACE='off')
with tempfile.TemporaryDirectory() as td:
 w=Path(td);p=w/'SKILL.md';p.write_text('Business instruction sentinel')
 for limit in [True,False]:
  calls=[]
  async def query(*,prompt,options):
   calls.append(options.max_turns)
   yield ResultMessage(subtype='error_max_turns' if limit else 'success',duration_ms=1,duration_api_ms=1,is_error=limit,num_turns=23 if limit else 1,session_id='stub',structured_output=None if limit else _sdk_routed())
  _install_fake_sdk(pytest.MonkeyPatch(),ClaudeAgentOptions,query,ResultMessage)
  b=TicketTurnBudget(24)
  r=run_claude_analyze(AnalyzeRequest(str(w),_sdk_ticket(),_sdk_routed(),artifact_dir=str(w/'out'),turn_budget=b,max_turns=24,repair_skill=load_repair_skill(p)))
  print('limit',limit,calls,b.remaining,r.ok,r.source,r.detail)
```

## S6、S7、S8 · 非法字段、写入失败与仓根发现

```python
import tempfile,os,json
from pathlib import Path
from unittest.mock import patch
from bugfix_platform.agents.cartographer.detect import discover_repo_roots
import bugfix_platform.sdk.codegraph as cg
from bugfix_platform.workflow.persist import persist_artifact
from bugfix_platform.agents.analyst.attempt import _coerce_ticket_entry
from tests.platform.test_analyze_sdk import _sdk_routed
from bugfix_platform.sdk.turn_budget import TicketTurnBudget
from tests.helpers import ensure_git_repo
with tempfile.TemporaryDirectory() as td:
 root=Path(td)
 for n in ['a','b','deep/c']:
  p=root/n;p.mkdir(parents=True);ensure_git_repo(p)
  (p/'.codegraph').mkdir();(p/'.codegraph/codegraph.db').write_bytes(b'x'*64)
 roots=discover_repo_roots(root)
 print('roots', [r.path for r in roots])
 with patch.dict(os.environ,BUGFIX_CODEGRAPH='1'),patch.object(cg,'resolve_codegraph_bin',return_value='stub'),patch.object(cg,'probe_codegraph_version',return_value='9.0.0'),patch.object(cg,'probe_index_stats',side_effect=lambda b,p: {'files':3} if p.name=='a' else {}):
  s=cg.ensure_codegraph(root,roots,init_missing=False)
  print('mounted',s.ready,s.roots,s.root_stats)
 try:print('deep',discover_repo_roots(root/'deep/c/.codegraph'))
 except Exception as e:print('inside',type(e).__name__)
 print('io',persist_artifact(str(root/'a/.codegraph/codegraph.db'),'x.json',{}))
 t=_coerce_ticket_entry({**_sdk_routed(),'defectId':'D1','attemptId':'a','confidence':'bad','decisionLedger':{'probe':1},'sdkTurnBudget':{'used':15},'followupRequest':{'question':'q'}})
 print('fallback',[(k,t.get(k)) for k in ['outcome','decisionLedger','sdkTurnBudget','followupRequest']])
 b=TicketTurnBudget(24);n=b.offer(max(1,b.remaining-2));b.charge(n,n+1);print('reserve',n,b.remaining,b.can_start)
```

## S9、S10 · 同名覆盖与补查入参捕获

```python
import tempfile,os
from pathlib import Path
from bugfix_platform.sdk.skill_inject import discover_analyze_skills,analyze_skills_addon
from bugfix_platform.workflow.run import run_three_agent_workflow
from bugfix_platform.agents.analyst import run_analyst
from tests.platform.test_routing_wiring import _repo,_batch
os.environ.update(BUGFIX_CODEGRAPH='0',BUGFIX_SKILLS_DIR='')
with tempfile.TemporaryDirectory() as td:
 root=Path(td);w=_repo(root)
 for k in ['explicit','env']:
  p=root/k/'probe'/'SKILL.md';p.parent.mkdir(parents=True);p.write_text('MARKER_'+k)
 os.environ['BUGFIX_SKILLS_DIR']=str(root/'env')
 s=discover_analyze_skills(w,extra_dirs=[root/'explicit'])
 print('overlay',[(x.name,x.body) for x in s if x.name=='probe'])
 os.environ['BUGFIX_SKILLS_DIR']=''
 calls=[]
 def analyst(**kw):
  calls.append({k:str(kw.get(k)) for k in ['repair_skill_path','extra_skill_dirs','agent3_mcp_tools','ticket_ids']})
  for k in ['repair_skill_path','agent3_mcp_tools']:kw.pop(k,None)
  return run_analyst(**kw)
 r=run_three_agent_workflow(work_dir=w,defect_batch=_batch(),artifact_dir=root/'out',cartography_profile='device_web',cartography_mode='heuristic',analyze_mode='heuristic',routing_mode='adaptive',followup_rounds=1,apply_fix=False,agent3=analyst,repair_skill_path=root/'explicit/probe/SKILL.md',extra_skill_dirs=[root/'explicit'],agent3_mcp_tools=['probe'])
 print(r.ok,r.error,calls)
```
