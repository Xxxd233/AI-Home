// One playback channel. Call stop() before sending a new user message.
export function speechPlayer(token) {
  let current;
  const headers = {Authorization: "Bearer " + token};
  function release(job) {
    if (current === job) current = undefined;
    if (job.url) URL.revokeObjectURL(job.url);
    job.url = undefined;
  }
  async function stop() {
    const job = current;
    if (!job) return;
    job.controller.abort();
    job.audio?.pause();
    release(job);
    if (!job.audio) {
      await fetch(job.path + "/stop", {method: "POST", headers, redirect: "error"});
    }
  }
  async function play(resident, source, auto = false) {
    if (!/^[a-z0-9_-]{1,40}$/.test(resident) || !/^[a-zA-Z0-9_-]{1,80}$/.test(source))
      throw Error("编号无效");
    if (current) await stop();
    if (current) return false;
    const job = {path: "/residents/"+resident+"/speech/"+source, controller: new AbortController()};
    current = job;
    try {
      const response = await fetch(job.path + "?auto=" + auto, {
        method:"POST", headers, signal:job.controller.signal, redirect:"error"
      });
      if (current !== job) return false;
      if (response.status === 204) { release(job); return false; }
      if (!response.ok) throw Error("语音请求失败 " + response.status);
      const blob = await response.blob();
      if (current !== job) return false;
      job.url = URL.createObjectURL(blob);
      job.audio = new Audio(job.url);
      job.audio.onended = job.audio.onerror = () => release(job);
      await job.audio.play();
      return current === job;
    } catch (error) {
      const stopped = job.controller.signal.aborted;
      release(job);
      if (!stopped) throw error;
      return false;
    }
  }
  return {play,stop};
}
