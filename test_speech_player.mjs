import assert from "node:assert/strict";
import {speechPlayer} from "./speech_player.mjs";
let paused=0, played=0, unblock;
globalThis.Audio=class {
  play(){ played++; }
  pause(){ paused++; }
};
const player=speechPlayer("demo");
globalThis.fetch=async()=>new Response("mock");
assert.equal(await player.play("fish","hello"),true);
await player.stop();
assert.equal(paused,1);
globalThis.fetch=path=>path.endsWith("/stop") ? Promise.resolve(new Response()) :
  new Promise(resolve=>{unblock=resolve;});
const waiting=player.play("fish","second");
await player.stop();
unblock(new Response("late"));
assert.equal(await waiting,false);
assert.equal(played,1);
