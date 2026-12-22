// A scheduled Worker only. No HTTP request, query or payload can select a repository or job.
import {sign} from "node:crypto";
import {Buffer} from "node:buffer";

const repo = "pankagsaini/volatility-lab";
const target = "https://api.github.com/repos/" + repo + "/actions/workflows/capture-health.yml";
const actor = "volatility-lab-scheduler[bot]";

function headers(token) {
  return {Authorization: "Bearer " + token, Accept: "application/vnd.github+json",
    "User-Agent": "VolatilityLab-Continuity", "Content-Type": "application/json"};
}

// Sign locally, restrict the installation grant again, and never persist access tokens.
export async function installationToken(now, env, request = fetch) {
  const {VL_APP_ID: app, VL_INSTALLATION_ID: installation, VL_APP_PRIVATE_KEY: key} = env;
  if (![app, installation].every(v => /^[1-9]\d*$/.test(v)) || !key) {
    throw new Error("Missing scheduler App configuration");
  }
  const encode = value => Buffer.from(JSON.stringify(value)).toString("base64url");
  const seconds = Math.floor(now / 1000);
  const payload = encode({alg:"RS256",typ:"JWT"}) + "." +
    encode({iat:seconds - 60, exp:seconds + 540, iss:app});
  let signature;
  try {
    signature = sign("RSA-SHA256", Buffer.from(payload), key).toString("base64url");
  } catch {
    throw new Error("Scheduler App signing failed");
  }
  const response = await request("https://api.github.com/app/installations/" + installation + "/access_tokens", {
    // Workers supports manual redirects. Reject every 3xx below without forwarding credentials.
    method:"POST", redirect:"manual", signal:AbortSignal.timeout(15000),
    headers:headers(payload + "." + signature),
    body:JSON.stringify({repositories:["volatility-lab"], permissions:{actions:"write"}})
  });
  if (!response.ok) throw new Error("GitHub App authorization returned " + response.status);
  const grant = await response.json();
  if (!grant.token || !(Date.parse(grant.expires_at) > now + 60000) ||
      grant.permissions?.actions !== "write" ||
      Object.keys(grant.permissions).some(k => !["metadata","actions"].includes(k)) ||
      grant.repositories?.length !== 1 || grant.repositories[0].full_name !== repo) {
    throw new Error("Invalid scheduler App grant");
  }
  return grant.token;
}

export async function tick(now, token, request = fetch) {
  if (!token) throw new Error("Missing GitHub Actions authorization");
  async function github(path, method = "GET", body) {
    const response = await request(target + path, {
      method, redirect: "manual", signal: AbortSignal.timeout(15000),
      headers: headers(token),
      body: body && JSON.stringify(body)
    });
    if (!response.ok) throw new Error("GitHub Actions returned " + response.status);
    if (method === "GET") return response.json();
    if (response.body) await response.body.cancel();
  }
  const workflow = await github("");
  if (workflow.state === "disabled_inactivity") await github("/enable", "PUT");
  else if (workflow.state !== "active") return "operator pause";
  const latest = await Promise.all(["workflow_dispatch","schedule"].map(async event => {
    const runs = await github("/runs?branch=master&per_page=10&event=" + event);
    return runs.workflow_runs.find(r =>
      (event === "schedule" || (r.actor?.login === actor && r.display_title === "Cloudflare backup")) &&
      (r.status !== "completed" || r.conclusion === "success"));
  }));
  const minute = (Math.floor(now / 60000) + 330) % 1440;
  const interval = minute >= 510 && minute < 975 ? 13 : 28;
  const age = run => (now - Date.parse(run.created_at)) / 60000;
  if (latest.some(r => r && r.status !== "completed" && age(r) < 20)) return "pending";
  // Exercise the independent dispatch path at least once every two hours.
  if (latest[0] && age(latest[0]) < 115 && latest.some(r => r && age(r) < interval)) return "current";
  await github("/dispatches","POST",{ref:"master", inputs:{cloudflare:"true"}});
  return "dispatched";
}

// The old schedule is a subset of the new one. On a delayed event we
// still check health, but never spend a different minute's publication slot.
export function workAt(t, now) {
  const d = new Date(t), minute = d.getUTCMinutes();
  const health = [11,26,41,56].includes(minute);
  const ist = (d.getUTCHours()*60 + minute + 330) % 1440;
  const skew = [1,2,3,4,5].includes(d.getUTCDay()) && ist>=557 && ist<=947 &&
    (ist-557)%6===0 && now>=t && Math.floor(t/60000)===Math.floor(now/60000);
  return {health,skew};
}

export async function publishHistory(token, request=fetch) {
  if (!token) throw new Error('Missing GitHub Actions authorization');
  // Do not re-enable a workflow paused by its owner. The existing guard in
  // the workflow deduplicates this with native cron and health catch-up.
  const response = await request('https://api.github.com/repos/'+repo+'/actions/workflows/skew-minute.yml/dispatches',{
    method:'POST', redirect:'manual', signal:AbortSignal.timeout(15000),
    headers:headers(token), body:JSON.stringify({ref:'master'})
  });
  if (!response.ok) throw new Error('History dispatch returned '+response.status);
  await response.body?.cancel();
  return 'requested';
}

export default {
  async scheduled(event, env) {
    const now = Date.now();
    const {health,skew}=workAt(event.scheduledTime,now);
    if(!health && !skew)return;
    const token=await installationToken(now,env);
    const outcomes=await Promise.allSettled([
      health ? tick(now,token) : 'idle',
      skew && workAt(event.scheduledTime,Date.now()).skew ? publishHistory(token) : 'idle'
    ]);
    console.log(JSON.stringify({health:outcomes[0].value||'failed',skew:outcomes[1].value||'failed'}));
    if(outcomes.some(r=>r.status==='rejected'))throw new Error('Scheduler dispatch failed');
  },
  fetch() { return new Response(null,{status:404}); }
};
