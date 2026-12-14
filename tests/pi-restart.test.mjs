// Installed resource, private tmux mailbox, public Pi API stubs; no model or runner exec.
import assert from "node:assert/strict";
import {execFile, execFileSync} from "node:child_process";
import {existsSync, mkdtempSync, mkdirSync, writeFileSync, chmodSync, rmSync} from "node:fs";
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

let pane;
const tmux = (...args) => execFileSync(tmuxBinary, ["-S",socket,...args], {encoding:"utf8",timeout:2000,
  env:{...original,HOME:root,XDG_CONFIG_HOME:root,ENV:"/dev/null",BASH_ENV:"/dev/null"}}).replace(/\n$/, "");
const get = option => tmux("display-message","-p","-t",pane,`#{${option}}`);
const set = (option,value) => tmux("set-option","-p","-t",pane,option,value);
const unset = option => tmux("set-option","-pqu","-t",pane,option);
let count=0;
const next = () => (++count).toString(16).padStart(32,"0");
let idle=true, pending=false, draft="", file=sessionFile, id="session-id", leaf="last", entries=[{id:"last"}], branch=entries;
let contextCwd=process.cwd(), headerCwd=process.cwd();
let afterClaim=()=>{}, deferred, defer=false, shutdowns=0, shutdownPromise=Promise.resolve(), failShutdown=false, deferShutdown=false, failInput=false;
let runtime, dispatch=Promise.resolve(), captured, waitStarts=0, inputReleases=0;
const baseline = new Set(process.listeners("exit"));
const exits = () => process.listeners("exit").filter(fn=>!baseline.has(fn));
const ctx={mode:"tui",hasUI:true,get cwd(){return contextCwd;},isIdle:()=>idle,hasPendingMessages:()=>pending,
  sessionManager:{getBranch:()=>branch,getEntries:()=>entries,getSessionFile:()=>file,getSessionId:()=>id,
    getLeafId:()=>leaf,getSessionDir:()=>root,getHeader:()=>({cwd:headerCwd})},
  ui:{getEditorText:()=>draft,onTerminalInput:()=>{if(failInput)throw Error("disposed UI");return()=>{inputReleases++;};}},
  shutdown(){shutdowns++;if(failShutdown)throw Error("sensitive path must not leak");
    if(!deferShutdown)shutdownPromise=runtime.fire("session_shutdown",{reason:"quit"});},
  async reload(){await runtime.fire("session_shutdown",{reason:"reload"}); runtime=load(); await runtime.fire("session_start",{reason:"reload"});},
};
function load(){
  const handlers=new Map(),commands=new Map();
  extension({on(name,fn){handlers.set(name,[...(handlers.get(name)??[]),fn]);},registerCommand:(name,command)=>commands.set(name,command),
    getCommands:()=>[...commands].map(([name,c])=>({name,source:"extension",description:c.description})),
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
function resetState(){idle=true;pending=false;draft="";file=sessionFile;id="session-id";leaf="last";entries=[{id:"last"}];branch=entries;contextCwd=process.cwd();headerCwd=process.cwd();
  process.argv=[...cli,"--offline"];process.execArgv=[];process.env.PATH=`${root}/bin:${original.PATH}`;afterClaim=()=>{};failShutdown=false;deferShutdown=false;failInput=false;shutdowns=0;captured=undefined;inputReleases=0;}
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
