<script setup lang="ts">
import { onMounted, ref } from "vue";
import { attempt, core, eur, get, runJob, say } from "../api";

const queries = ref<any[]>([]), cohorts = ref<any>(null);
const form = ref({ label: "", text: "", catalog_id: "", brand_id: "" });
const catalog = ref(""), brand = ref("");
const load = async () => (queries.value = (await attempt(() => get("market/queries"))) ?? []);
const stats = async () => {
  const p = new URLSearchParams();
  if (catalog.value) p.set("catalog", catalog.value);
  if (brand.value) p.set("brand", brand.value);
  cohorts.value = await attempt(() => get(`market/cohorts?${p}`));
};
onMounted(() => { void load(); void stats(); });
const add = async () => {
  const f = form.value;
  const r = await attempt(() => core("POST", "market/queries", {
    label: f.label, text: f.text, catalog_id: f.catalog_id ? Number(f.catalog_id) : null, brand_id: f.brand_id ? Number(f.brand_id) : null,
  }), "Requête ajoutée");
  if (r) { form.value = { label: "", text: "", catalog_id: "", brand_id: "" }; await load(); }
};
const toggle = async (q: any) => { await attempt(() => core("PATCH", `market/queries/${q.id}`, { active: !q.active })); await load(); };
const collect = async () => {
  say("Collecte lancée");
  if (await attempt(() => runJob("collect_market"), "Collecte terminée")) { await load(); await stats(); }
};
</script>
<template>
  <h1>Marché</h1>
  <div class="row">
    <input v-model="form.label" placeholder="Nom" /><input v-model="form.text" placeholder="Recherche (ex. levi's 501)" />
    <input v-model="form.catalog_id" placeholder="Catégorie id" size="10" /><input v-model="form.brand_id" placeholder="Marque id" size="10" />
    <button class="primary" :disabled="!form.label" @click="add">Ajouter</button><button @click="collect">Collecter maintenant</button>
  </div>
  <table style="margin-top:10px"><thead><tr><th>Requête</th><th>Texte</th><th class="n">Annonces</th><th class="n">Disparues</th><th>Active</th></tr></thead>
    <tbody><tr v-for="q in queries" :key="q.id"><td>{{ q.label }}</td><td>{{ q.text }}</td><td class="n">{{ q.listings }}</td><td class="n">{{ q.gone }}</td>
      <td><button @click="toggle(q)">{{ q.active ? "oui" : "non" }}</button></td></tr></tbody></table>
  <h2>Prix du marché</h2>
  <div class="row"><input v-model="catalog" placeholder="Catégorie id" size="10" /><input v-model="brand" placeholder="Marque (titre)" /><button @click="stats">Voir</button></div>
  <template v-if="cohorts && cohorts.overall.n">
    <div class="grid" style="margin-top:8px">
      <div class="card kpi"><b>{{ cohorts.overall.n }}</b><span>annonces ({{ cohorts.overall.gone }} disparues)</span></div>
      <div class="card kpi"><b>{{ eur(cohorts.overall.median) }}</b><span>médiane</span></div>
      <div class="card kpi"><b>{{ eur(cohorts.overall.p25) }} – {{ eur(cohorts.overall.p75) }}</b><span>quartiles 25 / 75</span></div>
      <div class="card kpi"><b>{{ cohorts.overall.avg_favs.toFixed(1) }}</b><span>favoris moyens</span></div>
    </div>
    <div class="row" style="align-items:flex-start;margin-top:8px">
      <table style="flex:1"><thead><tr><th>Taille</th><th class="n">N</th><th class="n">Médiane</th></tr></thead><tbody><tr v-for="s in cohorts.bySize" :key="s.size"><td>{{ s.size }}</td><td class="n">{{ s.n }}</td><td class="n">{{ eur(s.median) }}</td></tr></tbody></table>
      <table style="flex:1"><thead><tr><th>État</th><th class="n">N</th><th class="n">Médiane</th></tr></thead><tbody><tr v-for="s in cohorts.byCondition" :key="s.condition"><td>{{ s.condition }}</td><td class="n">{{ s.n }}</td><td class="n">{{ eur(s.median) }}</td></tr></tbody></table>
    </div>
  </template>
  <p v-else class="mute">Pas encore de données pour ce filtre.</p>
</template>
