<script setup lang="ts">
import { onMounted, onUnmounted, ref } from "vue";
import { attempt, core, day, eur, get, runJob, say } from "../api";

const tab = ref<"feed" | "monitors" | "purchases" | "watches" | "roi">("feed");
const feed = ref<any[]>([]), monitors = ref<any[]>([]), purchases = ref<any[]>([]), watches = ref<any[]>([]), roi = ref<any>(null);
const minScore = ref(0);
const url = ref(""), mname = ref(""), parsed = ref<any>(null);
const w = ref({ id: "", below: "" });
const typed = ref<Record<number, string>>({});
let es: EventSource | null = null;

const loadFeed = async () => (feed.value = (await attempt(() => get(`sourcing/feed?min_score=${minScore.value}`))) ?? []);
const loadAll = async () => {
  await loadFeed();
  monitors.value = (await attempt(() => get("sourcing/monitors"))) ?? [];
  purchases.value = (await attempt(() => get("sourcing/purchases"))) ?? [];
  watches.value = (await attempt(() => get("sourcing/watches"))) ?? [];
  roi.value = await attempt(() => get("sourcing/roi"));
};
onMounted(() => {
  void loadAll();
  es = new EventSource("/api/sourcing/stream");
  es.addEventListener("card", (e) => { feed.value = [JSON.parse((e as MessageEvent).data), ...feed.value].slice(0, 200); });
});
onUnmounted(() => es?.close());

const score = (c: any) => Number(c.score?.deal_score ?? 0);
const act = async (code: string, id: number) => {
  const r = await attempt(() => runJob("sourcing_action", { data: `${code}:${id}` }, 60_000));
  if (r) { say(r.reply ?? "OK"); await loadAll(); }
};
const parse = async () => (parsed.value = await attempt(() => core("POST", "sourcing/parse-url", { url: url.value })));
const addMonitor = async () => {
  const p = parsed.value;
  const r = await attempt(() => core("POST", "monitors", { name: mname.value, url: url.value, filters: p?.filters ?? {} }), "Veille créée");
  if (r) { url.value = mname.value = ""; parsed.value = null; await loadAll(); }
};
const patchMonitor = async (m: any, body: object) => { await attempt(() => core("PATCH", `monitors/${m.id}`, body)); await loadAll(); };
const delMonitor = async (m: any) => { if (confirm(`Supprimer « ${m.name} » ?`)) { await attempt(() => core("DELETE", `monitors/${m.id}`)); await loadAll(); } };
const addWatch = async () => {
  await attempt(() => core("POST", "price-watches", { vinted_item_id: Number(w.value.id), alert_below: w.value.below ? Number(w.value.below) : null }), "Suivi ajouté");
  w.value = { id: "", below: "" };
  await loadAll();
};
const delWatch = async (x: any) => { await attempt(() => core("DELETE", `price-watches/${x.id}`)); await loadAll(); };
// Payment: the human types the exact total shown by Vinted; the Core refuses on any mismatch.
const confirmPay = async (p: any) => {
  const total = typed.value[p.id];
  if (!total || !confirm(`Payer exactement ${total} € pour « ${p.title} » ?`)) return;
  const r = await attempt(() => runJob("purchase_confirm", { id: p.id, total }, 120_000));
  if (r?.refused) say(r.refused, true); else if (r) say(`Achat : ${r.state}`);
  await loadAll();
};
const step = async (kind: string, p: any) => { const r = await attempt(() => runJob(kind, { id: p.id }, 60_000)); if (r?.refused) say(r.refused, true); await loadAll(); };
const stateClass = (s: string) => (["PAID", "RECEIVED"].includes(s) ? "ok" : ["UNCERTAIN", "CANCELLED"].includes(s) ? "bad" : "warn");
</script>
<template>
  <h1>Sourcing</h1>
  <div class="row"><button v-for="t in (['feed','monitors','purchases','watches','roi'] as const)" :key="t" :class="{ primary: tab === t }" @click="tab = t">
    {{ { feed: 'Flux', monitors: 'Veilles', purchases: 'Achats', watches: 'Prix suivis', roi: 'ROI' }[t] }}</button></div>

  <section v-if="tab === 'feed'">
    <div class="row" style="margin:10px 0"><label>Score mini <input type="number" v-model.number="minScore" style="width:70px" @change="loadFeed" /></label><span class="mute">En direct (les nouvelles cartes arrivent seules)</span></div>
    <div class="grid">
      <div v-for="c in feed" :key="c.vinted_item_id" class="card">
        <img v-if="c.photo" :src="c.photo" style="width:100%;height:180px;object-fit:cover;border-radius:6px" loading="lazy" referrerpolicy="no-referrer" />
        <div class="row"><b>{{ eur(c.price) }}</b><span class="mute">total {{ eur(c.total_price) }}</span><span class="tag" :class="score(c) >= 70 ? 'ok' : ''">{{ score(c).toFixed(0) }}</span></div>
        <div>{{ c.title }}</div><div class="mute">{{ c.brand }} · {{ c.size }} · {{ c.condition }} · {{ c.monitor }}</div>
        <div class="mute" v-if="c.score?.est_margin !== undefined">marge estimée {{ eur(c.score.est_margin) }} · revente {{ eur(c.score.est_resale) }}<span v-if="c.score.weak"> · estimation fragile</span></div>
        <div class="row" style="margin-top:6px">
          <a :href="c.url" target="_blank" rel="noopener noreferrer">Voir</a>
          <button @click="act('fav', c.vinted_item_id)">♥</button><button @click="act('off', c.vinted_item_id)">Offre</button>
          <button class="primary" @click="act('buy', c.vinted_item_id)">Acheter…</button><button @click="act('ign', c.vinted_item_id)">✕</button>
          <button class="danger" title="Ignorer ce vendeur" @click="act('mute', c.seller_id)">Muter</button>
        </div>
      </div>
    </div>
  </section>

  <section v-if="tab === 'monitors'">
    <div class="card row" style="margin:10px 0">
      <input v-model="mname" placeholder="Nom" /><input v-model="url" placeholder="Colle une URL de recherche vinted.fr" style="flex:1;min-width:260px" />
      <button @click="parse">Analyser</button><button class="primary" :disabled="!mname || !parsed" @click="addMonitor">Créer</button>
    </div>
    <pre v-if="parsed" class="card mute">{{ JSON.stringify(parsed, null, 1) }}</pre>
    <table><thead><tr><th>Veille</th><th class="n">Vues</th><th class="n">Alertes</th><th>Dernier passage</th><th>État</th><th></th></tr></thead>
      <tbody><tr v-for="m in monitors" :key="m.id"><td>{{ m.name }}</td><td class="n">{{ m.seen }}</td><td class="n">{{ m.alerts }}</td><td>{{ day(m.last_run_at) }}</td>
        <td><span class="tag" :class="m.paused_reason ? 'bad' : m.active ? 'ok' : ''">{{ m.paused_reason ?? (m.active ? "active" : "arrêtée") }}</span></td>
        <td class="row"><button @click="patchMonitor(m, { active: !m.active, paused_reason: null })">{{ m.active && !m.paused_reason ? "Pause" : "Reprendre" }}</button><button class="danger" @click="delMonitor(m)">Suppr.</button></td></tr></tbody></table>
  </section>

  <section v-if="tab === 'purchases'">
    <p class="mute">Aucun paiement sans toi : tape le total exact affiché, le Core compare avant de payer.</p>
    <table><thead><tr><th>Article</th><th>État</th><th class="n">Total annoncé</th><th>Action</th></tr></thead>
      <tbody><tr v-for="p in purchases" :key="p.id"><td>{{ p.title }}<div class="mute">{{ p.note }}</div></td><td><span class="tag" :class="stateClass(p.state)">{{ p.state }}</span></td><td class="n">{{ eur(p.quoted_total) }}</td>
        <td class="row">
          <template v-if="p.state === 'AWAITING_HUMAN'"><input v-model="typed[p.id]" placeholder="Total exact (ex. 12.40)" size="14" /><button class="primary" @click="confirmPay(p)">Payer</button><button class="danger" @click="step('purchase_cancel', p)">Annuler</button></template>
          <button v-if="p.state === 'PAID'" @click="step('purchase_in_transit', p)">En transit</button>
          <button v-if="['PAID','IN_TRANSIT'].includes(p.state)" @click="step('purchase_received', p)">Reçu</button>
          <span v-if="p.state === 'UNCERTAIN'" class="neg">Vérifie sur Vinted avant toute chose</span></td></tr></tbody></table>
  </section>

  <section v-if="tab === 'watches'">
    <div class="row" style="margin:10px 0"><input v-model="w.id" placeholder="Id annonce Vinted" /><input v-model="w.below" type="number" placeholder="Alerte sous (€)" /><button class="primary" :disabled="!w.id" @click="addWatch">Suivre</button></div>
    <table><thead><tr><th>Annonce</th><th class="n">Prix initial</th><th class="n">Prix actuel</th><th class="n">Alerte sous</th><th></th></tr></thead>
      <tbody><tr v-for="x in watches" :key="x.id"><td><a :href="x.url" target="_blank" rel="noopener noreferrer">{{ x.title ?? x.vinted_item_id }}</a></td><td class="n">{{ eur(x.first_price) }}</td><td class="n">{{ eur(x.last_price) }}</td><td class="n">{{ eur(x.alert_below) }}</td><td><button @click="delWatch(x)">Arrêter</button></td></tr></tbody></table>
  </section>

  <section v-if="tab === 'roi' && roi">
    <h2>Estimé vs réel</h2>
    <table><thead><tr><th>Achat</th><th class="n">Marge estimée</th><th class="n">Marge réelle</th><th class="n">Écart</th><th class="n">Jours</th></tr></thead>
      <tbody><tr v-for="p in roi.purchases" :key="p.id"><td>{{ p.title }}</td><td class="n">{{ eur(p.est_margin) }}</td><td class="n">{{ eur(p.real_margin) }}</td>
        <td class="n" :class="p.error === null ? '' : p.error >= 0 ? 'pos' : 'neg'">{{ p.error === null ? "—" : eur(p.error) }}</td><td class="n">{{ p.days === null ? "—" : Number(p.days).toFixed(0) }}</td></tr></tbody></table>
    <h2>Par veille</h2>
    <table><thead><tr><th>Veille</th><th class="n">Achats</th><th class="n">Vendus</th><th class="n">Estimé</th><th class="n">Réel</th></tr></thead>
      <tbody><tr v-for="g in roi.byMonitor" :key="g.name"><td>{{ g.name }}</td><td class="n">{{ g.n }}</td><td class="n">{{ g.sold }}</td><td class="n">{{ eur(g.est) }}</td><td class="n">{{ eur(g.real) }}</td></tr></tbody></table>
    <h2>Par marque</h2>
    <table><thead><tr><th>Marque</th><th class="n">Achats</th><th class="n">Vendus</th><th class="n">Estimé</th><th class="n">Réel</th></tr></thead>
      <tbody><tr v-for="g in roi.byBrand" :key="g.name"><td>{{ g.name }}</td><td class="n">{{ g.n }}</td><td class="n">{{ g.sold }}</td><td class="n">{{ eur(g.est) }}</td><td class="n">{{ eur(g.real) }}</td></tr></tbody></table>
  </section>
</template>
