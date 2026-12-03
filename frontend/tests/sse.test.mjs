import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import ts from 'typescript';
const source = await readFile(new URL('../src/commerce/sse.ts', import.meta.url), 'utf8');
const compiled = ts.transpileModule(source, {compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.ESNext}});
const {readSSE} = await import(`data:text/javascript;base64,${Buffer.from(compiled.outputText).toString('base64')}`);

test('UTF-8, CRLF, comments, multiple frames and fragmented network reads', async () => {
  const bytes = new TextEncoder().encode(': heartbeat\r\n\r\nevent: token\r\ndata: {"text":"栖物🛒"}\r\n\r\nevent: done\ndata: {\ndata: "ok":true}\n\n');
  const body = new ReadableStream({start(c){for(const b of bytes)c.enqueue(Uint8Array.of(b));c.close();}});
  const events=[];
  await readSSE(body,(event,data)=>{events.push({event,data});});
  assert.deepEqual(events,[{event:'token',data:{text:'栖物🛒'}},{event:'done',data:{ok:true}}]);
});
test('token is delivered before the connection finishes', async () => {
  let controller;
  const body = new ReadableStream({start(c){controller=c;}});
  let delivered;
  const seen = new Promise(resolve=>{delivered=resolve;});
  const reading=readSSE(body,(event,data)=>{delivered(data);});
  controller.enqueue(new TextEncoder().encode('event: token\ndata: {"text":"第一段"}\n\n'));
  assert.deepEqual(await seen,{text:'第一段'});
  controller.close();
  await reading;
});
test('incomplete frame is not committed and terminal callback cancels reader', async () => {
  let cancelled=false;
  const body=new ReadableStream({start(c){c.enqueue(new TextEncoder().encode('event: done\ndata: {}\n\nevent: token\ndata: invalid'));},cancel(){cancelled=true;}});
  let count=0;
  await readSSE(body,()=>{count++;return false;});
  assert.equal(count,1);assert.equal(cancelled,true);
  const truncated=new ReadableStream({start(c){c.enqueue(new TextEncoder().encode('event: done\ndata: {}'));c.close();}});
  await readSSE(truncated,()=>{throw new Error('should not dispatch partial frame');});
});
