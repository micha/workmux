// Installed resource, private tmux mailbox, public Pi API stubs; no model or runner exec.
import assert from "node:assert/strict";
import {execFile, execFileSync} from "node:child_process";
import {existsSync, mkdtempSync, mkdirSync, writeFileSync, chmodSync, rmSync, symlinkSync} from "node:fs";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {setTimeout as delay} from "node:timers/promises";
import {pathToFileURL} from "node:url";
import {promisify} from "node:util";
const {default: extension, restartArguments, restartExecutable} = await import(pathToFileURL(process.argv[2]).href);
const exec = promisify(execFile);
const root = mkdtempSync(join(tmpdir(), "wmux-restart-"));
const socket = join(root, "socket ,; $");
const original = {...process.env};
const tmuxBinary = original.PATH.split(":").map(dir=>join(dir,"tmux")).find(existsSync);
const argv = process.argv;
const execArgv = process.execArgv;
const clock = Date.now;
const execve = process.execve;
const tty = Object.getOwnPropertyDescriptor(process.stdout, "isTTY");
const write = process.stderr.write;
const tokenOption = "@workmux-pi-reload-token", capability = "@workmux-pi-restart-token";
const requestOption = "@workmux-pi-reload-request", resultOption = "@workmux-pi-reload-result";
const cli = [process.execPath, join(root, "cli.js")];
const sessionFile = join(root, "saved ' $ ; $(not-a-command).jsonl");
writeFileSync(sessionFile, "fixture\n");
mkdirSync(join(root,"bin"));
writeFileSync(join(root,"bin","pi"), "#!/bin/sh\nexit 0\n");
chmodSync(join(root,"bin","pi"), 0o755);

// Closed argv policy: preserve restrictions in literal order, consume flag-like
// values, drop selectors/stale session settings and never replay initial input.
const kept = ["--tools","read","-xt","write","-e","path $ ; '","--extension","--looks-like-flag",
  "--no-extensions","--skill","./skill","--no-mcp","--models","foo/*:high","--append-system-prompt","literal $(text)",
  "--offline","--mode","text","--tui-mode","regular","--approve"];
assert.deepEqual(restartArguments([...cli,...kept]), kept);
assert.deepEqual(restartArguments([...cli,"--agent-dir","./agent", "--session","old", "-c", "--resume","--fork","old",
  "--session-id","old", "--session-dir","old", "--provider","old", "--model","old", "--thinking","high", "-n","old",
  "--no-session","@input","initial prompt","--","--api-key","ignored input"]), []);
for (const args of [["--api-key","secret"],["--unknown-restriction"],["--tools"],["--mode","rpc"],["--mode","json"],
  ["--print"],["--tui-mode","wrong"],["--tools=read"],["-x"],["--agent-dir"]]) assert.equal(restartArguments([...cli,...args]), undefined);
assert.equal(restartArguments(["wrapper",...cli]), undefined);
assert.equal(restartArguments([process.execPath, "relative/cli.js"]), undefined);
assert.equal(restartExecutable(`:${root}/bin`), undefined);
assert.equal(restartExecutable(`relative:${root}/bin`), undefined);
assert.equal(restartExecutable(join(root,"bin")), join(root,"bin","pi"));
assert.equal(restartExecutable(join(root,"absent")), undefined);
assert.deepEqual(restartArguments([...cli,...kept,"--name","stale","--model","stale","--thinking","high"],true),kept);
for(const selector of [["--session","old"],["--session-id","old"],["--fork","old"],["--continue"],["-c"],["--resume"],["-r"],["--no-session"]])
  assert.equal(restartArguments([...cli,...selector],true),undefined,selector.join(" "));
assert.deepEqual(restartArguments([...cli,"--","--session","one-shot input"],true),[]);

let pane;
const tmux = (...args) => execFileSync(tmuxBinary, ["-S",socket,...args], {encoding:"utf8",timeout:2000,
  env:{...original,HOME:root,XDG_CONFIG_HOME:root,ENV:"/dev/null",BASH_ENV:"/dev/null"}}).replace(/\n$/, "");
const get = option => tmux("display-message","-p","-t",pane,`#{${option}}`);
const set = (option,value) => tmux("set-option","-p","-t",pane,option,value);
const unset = option => tmux("set-option","-pqu","-t",pane,option);
let count=0;
const next = () => (++count).toString(16).padStart(32,"0");
let idle=true, pending=false, draft="", file=sessionFile, id="session-id", leaf="last", entries=[{id:"last"}], branch=entries;
let contextCwd=process.cwd(), headerCwd=process.cwd(), sessionDir=root, sessionName, thinking="off", model={provider:"unknown",id:"unknown"}, parentSession;
let afterClaim=()=>{}, deferred, defer=false, shutdowns=0, shutdownPromise=Promise.resolve(), failShutdown=false, deferShutdown=false, failInput=false;
let runtime, dispatch=Promise.resolve(), captured, waitStarts=0, inputReleases=0;
const baseline = new Set(process.listeners("exit"));
const exits = () => process.listeners("exit").filter(fn=>!baseline.has(fn));
const ctx={mode:"tui",hasUI:true,get cwd(){return contextCwd;},get model(){return model;},isIdle:()=>idle,hasPendingMessages:()=>pending,
  sessionManager:{getBranch:()=>branch,getEntries:()=>entries,getSessionFile:()=>file,getSessionId:()=>id,
    getLeafId:()=>leaf,getSessionDir:()=>sessionDir,getSessionName:()=>sessionName,getHeader:()=>({id,cwd:headerCwd,parentSession})},
  ui:{getEditorText:()=>draft,onTerminalInput:()=>{if(failInput)throw Error("disposed UI");return()=>{inputReleases++;};}},
  shutdown(){shutdowns++;if(failShutdown)throw Error("sensitive path must not leak");
    if(!deferShutdown)shutdownPromise=runtime.fire("session_shutdown",{reason:"quit"});},
  async reload(){await runtime.fire("session_shutdown",{reason:"reload"}); runtime=load(); await runtime.fire("session_start",{reason:"reload"});},
};
function load(){
  const handlers=new Map(),commands=new Map();
  extension({on(name,fn){handlers.set(name,[...(handlers.get(name)??[]),fn]);},registerCommand:(name,command)=>commands.set(name,command),
    getCommands:()=>[...commands].map(([name,c])=>({name,source:"extension",description:c.description})),getThinkingLevel:()=>thinking,
    async exec(command,args,options){
      if(command==="workmux")return{code:0,stdout:""};
      if(args[2]==="wait-for")waitStarts++;
      const result=await exec(tmuxBinary,args,options);
      if(result.stdout==="accepted\n"&&args.at(-1).includes(":restarting:"))afterClaim();
      return {code:0,stdout:result.stdout};
    },
    sendUserMessage(text,options){assert.equal(text,"/workmux-internal-reload");assert.deepEqual(options,{expandPromptTemplates:true});
      const invoke=()=>commands.get("workmux-internal-reload").handler("",ctx);
      if(defer)deferred=invoke;else dispatch=invoke();},
  });
  return{async fire(name,event={},context=ctx){for(const fn of handlers.get(name)??[])await fn(event,context);}};
}
async function until(read,predicate,label){for(let n=0;n<200;n++){const v=read();if(predicate(v))return v;await delay(5);}throw Error(`Timeout ${label}: ${read()}`);}
const resultIs = expected => until(()=>get(resultOption),v=>v===expected,expected);
function request(action="restart",deadline=Date.now()+5000){const token=get(tokenOption),rid=next();unset(resultOption);
  set(requestOption,`${token}:${rid}:${deadline}${action==="restart"?":restart":""}`);tmux("wait-for","-S",`workmux-pi-reload-${token}`);return rid;}
async function start(reason="startup",context=ctx){runtime=load();await runtime.fire("session_start",{reason},context);}
async function stop(reason="new"){await runtime.fire("session_shutdown",{reason});await delay(5);}
async function commit(){const rid=request();await until(()=>shutdowns,v=>v>0,"shutdown commit");await dispatch;await shutdownPromise;
  assert.equal(exits().length,1);assert.equal(inputReleases,1);exits()[0](0);assert.equal(inputReleases,1);assert.ok(captured);return rid;}
function resetState(){idle=true;pending=false;draft="";file=sessionFile;id="session-id";leaf="last";entries=[{id:"last"}];branch=entries;contextCwd=process.cwd();headerCwd=process.cwd();sessionDir=root;sessionName=undefined;thinking="off";model={provider:"unknown",id:"unknown"};parentSession=undefined;
  process.argv=[...cli,"--offline"];process.execArgv=[];process.env.PATH=`${root}/bin:${original.PATH}`;afterClaim=()=>{};failShutdown=false;deferShutdown=false;failInput=false;shutdowns=0;captured=undefined;inputReleases=0;}
function freshState(){resetState();id=`fresh-source-${next()}`;file=join(root,`${id} planned.jsonl`);sessionName="current ' $ ; name";thinking="high";
  model={provider:"offline-provider",id:"offline-model"};entries=[
    {type:"session_info",id:"name",parentId:null,name:sessionName},
    {type:"model_change",id:"model",parentId:"name",provider:model.provider,modelId:model.id},
    {type:"thinking_level_change",id:"thinking",parentId:"model",thinkingLevel:thinking},
  ];leaf="thinking";branch=entries;}
function freshReplacement(){id=`fresh-replacement-${next()}`;file=join(root,`${id} planned.jsonl`);
  entries=entries.map((entry,index)=>({...entry,id:`replacement-${index}`,parentId:index?`replacement-${index-1}`:null}));
  leaf=entries.at(-1)?.id??null;branch=entries;}
try{
  for(const key of Object.keys(process.env))if(key.startsWith("WORKMUX_TEAM_"))delete process.env[key];
  tmux("-f","/dev/null","new-session","-d","-s","restart","sleep 60");pane=tmux("display-message","-p","#{pane_id}");
  process.env.TMUX=`${socket},123,0`;process.env.TMUX_PANE=pane;
  Object.defineProperty(process.stdout,"isTTY",{value:true,configurable:true});
  process.stderr.write=()=>true;
  process.execve=(executable,args,env)=>{captured={executable,args,env};throw Error("mock exec only, never replace runner");};
  resetState();await start();assert.equal(get(capability),get(tokenOption));
  for(const [change,status] of [[()=>idle=false,"busy"],[()=>pending=true,"busy"],[()=>draft=" ","draft"],
    [()=>file=undefined,"session"],[()=>file=root,"session"],[()=>leaf="older","branch"],
    [()=>process.argv=[...cli,"--api-key","not-logged"],"launch"],
    [()=>headerCwd=join(root,"original-project"),"launch"],
    [()=>process.execArgv=["--permission","--allow-fs-read=/restricted"],"launch"],
    [()=>process.execArgv=["--import","wrapper.mjs"],"launch"],[()=>process.env.PATH="relative","executable"]]){
    resetState();change();await resultIs(`${request()}:${status}`);assert.equal(shutdowns,0);
  }
  resetState();
  for(const invalid of [
    `${"f".repeat(32)}:${next()}:${Date.now()+5000}:restart`,
    `${get(tokenOption)}:${next()}:0:restart`,
    `${get(tokenOption)}:${next()}:${Date.now()+120000}:restart`,
    `${get(tokenOption)}:${next()}:${Date.now()+5000}:restart:reload`,
    `${get(tokenOption)}:${next()}:${Date.now()+5000}:restart\n`,
  ]){
    unset(resultOption);set(requestOption,invalid);const previous=waitStarts;
    tmux("wait-for","-S",`workmux-pi-reload-${get(tokenOption)}`);
    await until(()=>waitStarts,v=>v>previous,"invalid restart rearm");assert.equal(get(resultOption),"");assert.equal(shutdowns,0);
  }
  resetState();await runtime.fire("ui_prompt_start");await resultIs(`${request()}:prompt`);await runtime.fire("ui_prompt_end");
  defer=true;await resultIs(`${request()}:busy`);defer=false;await deferred();assert.equal(shutdowns,0);
  for(const change of [()=>{draft="new draft";},()=>{leaf="changed";},()=>{set(capability,"f".repeat(32));}]){
    resetState();set(capability,get(tokenOption));afterClaim=change;const rid=request();
    await until(()=>get(resultOption),v=>v.startsWith(rid+":"),"claim");await dispatch;await delay(10);assert.equal(shutdowns,0);
  }
  resetState();set(capability,get(tokenOption));
  const now=Date.now;afterClaim=()=>{Date.now=()=>now()+6000;};request();
  await until(()=>get(resultOption),v=>v.includes(":restarting:"),"expiring claim");await dispatch;Date.now=now;
  assert.equal(shutdowns,0);assert.equal(exits().length,0);
  resetState();set(capability,get(tokenOption));failShutdown=true;await resultIs(`${request()}:failed`);assert.equal(exits().length,0);
  resetState();failInput=true;await resultIs(`${request()}:failed`);assert.equal(exits().length,0);assert.equal(shutdowns,0);
  await stop("quit");assert.equal(captured,undefined);await start();
  resetState();deferShutdown=true;request();await until(()=>shutdowns,v=>v===1,"deferred shutdown");await dispatch;
  const committedClaim=get(resultOption);const previousWait=waitStarts;
  tmux("wait-for","-S",`workmux-pi-reload-${get(tokenOption)}`);
  await until(()=>waitStarts,v=>v>previousWait,"duplicate restart rearm");assert.equal(get(resultOption),committedClaim);
  await resultIs(`${request("reload")}:busy`);await resultIs(`${request()}:busy`);assert.equal(shutdowns,1);
  await runtime.fire("agent_start");assert.equal(exits().length,0);await stop("quit");assert.equal(captured,undefined);

  // Old process prepares only a claim. Only new interactive startup may issue
  // restarted, with the exact request, same PID/pane, matching branch and owner.
  for(const variant of ["matching","ancestor","file","branch","cwd","pid","pane","expired","reload","malformed","cancelled-mailbox"]){
    resetState();await start();const oldToken=get(tokenOption);const rid=await commit();
    assert.equal(get(resultOption),`${rid}:restarting:${process.pid}`);assert.equal(process.env.WORKMUX_PI_RESTART,undefined);
    assert.deepEqual(captured.args.slice(-4),["--session-dir",root,"--session",sessionFile]);
    let marker=captured.env.WORKMUX_PI_RESTART;
    if(variant==="ancestor"){leaf="startup-metadata";entries=[{id:"last"},{id:leaf}];branch=entries;}
    if(variant==="file")file=join(root,"different.jsonl");
    if(variant==="cwd")contextCwd=join(root,"different-project");
    if(variant==="branch"){leaf="other";branch=[{id:"other"}];}
    if(variant==="pid")marker=marker.replace(`:${process.pid}:`,`:${process.pid+1}:`);
    if(variant==="pane")marker=marker.replace(`:${pane}:`,":%999:");
    if(variant==="expired")marker=marker.split(":").map((v,i)=>i===5?"1":v).join(":");
    if(variant==="malformed")marker+="\n";
    if(variant==="cancelled-mailbox")unset(requestOption);
    process.env.WORKMUX_PI_RESTART=marker;
    await start(variant==="reload"?"reload":"startup");
    assert.equal(process.env.WORKMUX_PI_RESTART,undefined);
    assert.notEqual(get(tokenOption),oldToken);assert.equal(get(capability),get(tokenOption));
    const expected=["matching","ancestor"].includes(variant)?"restarted":["file","branch","cwd"].includes(variant)?"mismatch":`restarting:${process.pid}`;
    assert.equal(get(resultOption),`${rid}:${expected}`,variant);
    await stop();
  }
  // Fresh persistence is a planned path, not an existing JSONL. Only replaceable
  // linear setup metadata may be discarded; no file may be fabricated to qualify.
  for(const [change,status] of [
    [()=>idle=false,"busy"],[()=>pending=true,"busy"],[()=>draft=" ","draft"],
    ...["user","assistant","system","toolResult"].map(role=>[
      ()=>{entries.push({type:"message",id:"history",parentId:leaf,message:{role,content:"do not lose"}});leaf="history";},"session"]),
    ...["custom","custom_message","compaction","usage","label","branch_summary","context_edit"].map(type=>[
      ()=>{entries.push({type,id:"state",parentId:leaf});leaf="state";},"session"]),
    [()=>entries[0].extra="unknown extension state","session"],
    [()=>entries[1].parentId=null,"session"],[()=>leaf="older","session"],
    [()=>{entries[1].id=entries[0].id;entries[2].parentId=entries[0].id;},"session"],
    [()=>entries[1].provider="","session"],[()=>entries[2].thinkingLevel="invalid","session"],
    [()=>parentSession="older.jsonl","session"],[()=>model=undefined,"session"],
    [()=>process.argv=[...cli,"--session-id","old-id"],"launch"],
    [()=>process.argv=[...cli,"--no-session"],"launch"],
    [()=>process.execArgv=["--permission"],"launch"],
  ]){
    await stop();freshState();change();await start();await resultIs(`${request()}:${status}`);assert.equal(shutdowns,0);
    assert.equal(existsSync(file),false);
  }
  for(const symlink of [false,true]){
    await stop();freshState();if(symlink)symlinkSync(join(root,"absent-target"),file);else mkdirSync(file);
    await start();await resultIs(`${request()}:session`);assert.equal(shutdowns,0);rmSync(file,{recursive:true,force:true});
  }
  // A loaded saved session that disappears, even if it contains only setup
  // metadata, must not become a fresh session after startup or /reload.
  await stop();freshState();file=sessionFile;await start();rmSync(file);
  await resultIs(`${request()}:session`);assert.equal(shutdowns,0);
  await resultIs(`${request("reload")}:applied`);await dispatch;
  await resultIs(`${request()}:session`);assert.equal(shutdowns,0);writeFileSync(file,"fixture\n");
  const provenanceKey=Symbol.for("workmux.pi.restart.persistence"),provenance=globalThis[provenanceKey];
  await stop();freshState();globalThis[provenanceKey]={version:99};await start();
  await resultIs(`${request()}:session`);assert.equal(shutdowns,0);globalThis[provenanceKey]=provenance;
  for(const reason of ["resume","fork","unknown"]){
    await stop();freshState();await start(reason);await resultIs(`${request()}:session`);assert.equal(shutdowns,0);
    await resultIs(`${request("reload")}:applied`);await dispatch;
    await resultIs(`${request()}:session`);assert.equal(shutdowns,0);
  }
  // Claim-to-shutdown races must recheck settings, history, launch policy and
  // file existence, not just the otherwise unchanged file/id/leaf tuple.
  for(const change of [()=>sessionName="changed",()=>thinking="low",()=>model={provider:"other",id:"other"},
    ()=>process.argv.push("--api-key","not-logged"),()=>{entries.push({type:"custom",id:"state",parentId:leaf});leaf="state";},
    ()=>writeFileSync(file,"unexpected external session\n")]){
    await stop();freshState();await start();afterClaim=change;const rid=request();
    await until(()=>get(resultOption),v=>v.startsWith(rid+":"),"fresh claim race");await dispatch;assert.equal(shutdowns,0);
    if(existsSync(file))rmSync(file);
  }
  // Fresh startup must independently prove empty persistent state and all
  // intended settings; old runtime claims or reused source IDs are insufficient.
  for(const variant of ["matching","reload-before","max","unnamed","sentinel","same-id","name","directory","model","thinking","cwd","history","file","mode","ephemeral","pid","pane","expired","reload","cancelled-mailbox"]){
    await stop();freshState();if(variant==="unnamed")sessionName=undefined;if(variant==="sentinel")model={provider:"unknown",id:"unknown"};
    if(variant==="max"){thinking="max";entries.at(-1).thinkingLevel=thinking;}
    process.argv=[...cli,"--name","stale name","--model","stale-model","--thinking","off","--tools","read"];
    await start();if(variant==="reload-before"){await resultIs(`${request("reload")}:applied`);await dispatch;}
    const oldToken=get(tokenOption),sourceId=id;const rid=await commit();
    assert.equal(get(resultOption),`${rid}:restarting:${process.pid}`);assert.equal(existsSync(file),false);
    assert.equal(captured.env.WORKMUX_PI_RESTART.split(":")[6],"1");
    assert.equal(captured.args.includes("--session"),false);assert.equal(captured.args.includes("--session-id"),false);
    assert.deepEqual(captured.args.slice(1,3),["--tools","read"]);
    assert.equal(captured.args.includes("--name"),variant!=="unnamed");
    assert.equal(captured.args.includes("--provider"),variant!=="sentinel");
    if(variant!=="unnamed")assert.equal(captured.args[captured.args.indexOf("--name")+1],sessionName);
    if(variant!=="sentinel")assert.equal(captured.args[captured.args.indexOf("--model")+1],model.id);
    assert.equal(captured.args[captured.args.indexOf("--thinking")+1],thinking);
    let marker=captured.env.WORKMUX_PI_RESTART;freshReplacement();process.argv=[...cli,...captured.args.slice(1)];
    if(variant==="same-id")id=sourceId;
    if(variant==="name")sessionName="wrong";
    if(variant==="directory")sessionDir=join(root,"wrong directory");
    if(variant==="model")model={provider:"other",id:"other"};
    if(variant==="thinking")thinking="low";
    if(variant==="cwd")contextCwd=join(root,"other project");
    if(variant==="history"){entries.push({type:"message",id:"history",parentId:leaf,message:{role:"user",content:"unexpected"}});leaf="history";}
    if(variant==="file")writeFileSync(file,"unexpected saved session\n");
    if(variant==="mode")marker=marker.split(":").map((v,i)=>i===6?"0":v).join(":");
    if(variant==="ephemeral")process.argv.push("--no-session");
    if(variant==="pid")marker=marker.replace(`:${process.pid}:`,`:${process.pid+1}:`);
    if(variant==="pane")marker=marker.replace(`:${pane}:`,":%999:");
    if(variant==="expired")marker=marker.split(":").map((v,i)=>i===5?"1":v).join(":");
    if(variant==="cancelled-mailbox")unset(requestOption);
    process.env.WORKMUX_PI_RESTART=marker;await start(variant==="reload"?"reload":"startup");
    assert.equal(process.env.WORKMUX_PI_RESTART,undefined);assert.notEqual(get(tokenOption),oldToken);
    const expected=["matching","reload-before","max","unnamed","sentinel"].includes(variant)?"restarted":["pid","pane","expired","reload","cancelled-mailbox"].includes(variant)?`restarting:${process.pid}`:"mismatch";
    assert.equal(get(resultOption),`${rid}:${expected}`,variant);if(variant==="file")rmSync(file);
  }
  // OS termination is a clean Pi quit too, but must disarm the image replacement.
  resetState();await start();const signalStub=()=>{};process.on("SIGTERM",signalStub);
  const signalRequest=request();await until(()=>shutdowns,v=>v===1,"signal commit");await dispatch;await shutdownPromise;
  process.emit("SIGTERM");process.off("SIGTERM",signalStub);assert.equal(exits().length,0);assert.equal(captured,undefined);
  assert.equal(get(resultOption),`${signalRequest}:restarting:${process.pid}`);
  resetState();const enabledExecve=process.execve;process.execve=undefined;await start();
  assert.equal(get(capability),"");await resultIs(`${request("reload")}:applied`);await dispatch;await stop();process.execve=enabledExecve;
  for(const mode of ["rpc","print","json"]){process.env.WORKMUX_PI_RESTART="malformed";await start("startup",{...ctx,mode});
    assert.equal(process.env.WORKMUX_PI_RESTART,undefined);assert.equal(get(tokenOption),"");assert.equal(get(capability),"");}
} finally{
  try{if(runtime)await stop();}finally{try{tmux("kill-server");}catch{}}
  Date.now=clock;process.argv=argv;process.execArgv=execArgv;process.execve=execve;process.stderr.write=write;
  if(tty)Object.defineProperty(process.stdout,"isTTY",tty);else delete process.stdout.isTTY;
  for(const key of Object.keys(process.env))if(!(key in original))delete process.env[key];Object.assign(process.env,original);
  rmSync(root,{recursive:true,force:true});
}
console.log("PASS: restart argv, preflight, guarded commit, shutdown, replacement-only receipt and headless checks");
