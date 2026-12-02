// First-run screen: explains the Strava app registration and starts OAuth.
import { esc } from "../lib/units.js";

const ERRORS = {
  access_denied: "Strava access was declined. Ground Covered needs it to read your activities.",
  activity_scope_missing: "Strava was connected without activity access. Tick “View data about your activities” when you approve.",
};

export function mount(el, { status, params }) {
  const port = location.port || "8000";
  const err = params.error ? ERRORS[params.error] || params.error : "";
  el.innerHTML = `
  <section class="connect">
    <h1 class="page-title" style="font:800 44px/1 var(--display);text-transform:uppercase;margin:0">Connect <span style="color:var(--run)">Strava</span></h1>
    <p class="sub" style="color:var(--ink-2);margin:0">Ground Covered runs on your computer and reads your activities with your own Strava API app.
      Nothing is sent anywhere except Strava.</p>
    ${err ? `<p class="note warn">${esc(err)}</p>` : ""}
    ${status?.has_strava_app ? `
      <p>Your Strava app is set up. Approve access and your history starts downloading.</p>
      <p><a class="btn primary" href="/auth/login">Connect with Strava</a></p>` : `
      <ol>
        <li>Open <a class="link" href="https://www.strava.com/settings/api" target="_blank" rel="noopener">strava.com/settings/api</a> and create an app.
          Set <b>Authorization Callback Domain</b> to <code>localhost</code>.</li>
        <li>In a terminal, run <code>groundcovered setup</code> and paste the Client ID and Client Secret.</li>
        <li>Approve access in the browser window it opens. Then come back here.</li>
      </ol>
      <p class="note">Already have them? Put <code>STRAVA_CLIENT_ID</code> and <code>STRAVA_CLIENT_SECRET</code> in
        <code>~/.groundcovered/.env</code> and restart <code>groundcovered serve --port ${esc(port)}</code>.</p>`}
  </section>`;
}
