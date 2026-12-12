// A scheduled Worker only. No HTTP request, query or payload can select a repository or job.
const target = "https://api.github.com/repos/pankagsaini/volatility-lab/actions/workflows/capture-health.yml";

export async function tick(now, token, request = fetch) {
  if (!token) throw new Error("Missing GitHub Actions authorization");
  let expiry = Date.parse("2027-09-30T00:00:00Z");
  async function github(path, method = "GET", body) {
    const response = await request(target + path, {
      method, redirect: "error", signal: AbortSignal.timeout(15000),
      headers: {Authorization: "Bearer " + token, Accept: "application/vnd.github+json",
        "User-Agent": "VolatilityLab-Continuity", "Content-Type": "application/json"},
      body: body && JSON.stringify(body)
    });
    if (!response.ok) throw new Error("GitHub Actions returned " + response.status);
    const announced = Date.parse(response.headers.get("github-authentication-token-expiration"));
    if (Number.isFinite(announced)) expiry = announced;
    if (method === "GET") return response.json();
    if (response.body) await response.body.cancel();
  }
  const workflow = await github("");
  if (workflow.state === "disabled_inactivity") await github("/enable", "PUT");
  else if (workflow.state !== "active") return "operator pause";
  const latest = await Promise.all(["workflow_dispatch","schedule"].map(async event => {
    const runs = await github("/runs?branch=master&per_page=10&event=" + event);
    return runs.workflow_runs.find(r =>
      (event === "schedule" || r.display_title?.startsWith("Cloudflare backup")) &&
      (r.status !== "completed" || r.conclusion === "success"));
  }));
  const minute = (Math.floor(now / 60000) + 330) % 1440;
  const interval = minute >= 510 && minute < 975 ? 13 : 28;
  const age = run => (now - Date.parse(run.created_at)) / 60000;
  if (latest.some(r => r && r.status !== "completed" && age(r) < 20)) return "pending";
  // Exercise the independent dispatch path at least once every two hours.
  if (latest[0] && age(latest[0]) < 115 && latest.some(r => r && age(r) < interval)) return "current";
  await github("/dispatches","POST",{ref:"master", inputs:{
    cloudflare:"true", credential_warning:String(expiry - now <= 35 * 86400000)
  }});
  return "dispatched";
}

export default {
  async scheduled(event, env) {
    console.log(await tick(event.scheduledTime, env.VL_ACTIONS_TOKEN));
  },
  fetch() { return new Response(null,{status:404}); }
};
