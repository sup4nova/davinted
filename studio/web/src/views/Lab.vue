<script setup lang="ts">
import { onMounted, ref } from "vue";
import { attempt, core, day, get } from "../api";

const list = ref<any[]>([]), result = ref<any>(null), reg = ref<any>(null);
const f = ref({ name: "", hypothesis: "", variable: "price_discount_pct", a: "0", b: "10" });
const load = async () => (list.value = (await attempt(() => get("lab/experiments"))) ?? []);
onMounted(load);
const create = async () => {
  const num = f.value.variable === "price_discount_pct";
  const val = (v: string) => (num ? { price_discount_pct: Number(v) } : { title_brand_first: v === "true" });
  const r = await attempt(() => core("POST", "experiments", {
    name: f.value.name, hypothesis: f.value.hypothesis || null, kind: "ab", variable: f.value.variable,
    variants: [{ name: "A", params: val(f.value.a) }, { name: "B", params: val(f.value.b) }],
  }), "Expérience créée");
  if (r) await load();
};
const act = async (e: any, action: "start" | "stop") => { await attempt(() => core("POST", `experiments/${e.id}/${action}`), "OK"); await load(); };
const show = async (e: any) => (result.value = await attempt(() => core("GET", `experiments/${e.id}/result`)));
const regress = async () => (reg.value = await attempt(() => core("GET", "lab/regression")));
</script>
<template>
  <h1>Lab</h1>
  <p class="mute">Une seule expérience active à la fois ; l'assignation des variantes est déterministe. Les résultats ne sont affichés comme significatifs qu'au-delà de l'échantillon minimal.</p>
  <div class="card row">
    <input v-model="f.name" placeholder="Nom" /><input v-model="f.hypothesis" placeholder="Hypothèse" />
    <select v-model="f.variable"><option value="price_discount_pct">Remise de prix (%)</option><option value="title_brand_first">Marque en tête du titre</option></select>
    <input v-model="f.a" size="6" placeholder="A" /><input v-model="f.b" size="6" placeholder="B" />
    <button class="primary" :disabled="!f.name" @click="create">Créer</button>
  </div>
  <table style="margin-top:10px"><thead><tr><th>Nom</th><th>Variable</th><th>Statut</th><th class="n">Articles</th><th>Début</th><th></th></tr></thead>
    <tbody><tr v-for="e in list" :key="e.id"><td>{{ e.name }}<div class="mute">{{ e.hypothesis }}</div></td><td>{{ e.variable }}</td><td><span class="tag" :class="{ ok: e.status === 'running' }">{{ e.status }}</span></td>
      <td class="n">{{ e.items }}</td><td>{{ day(e.started_at) }}</td>
      <td class="row"><button v-if="e.status === 'draft'" @click="act(e, 'start')">Démarrer</button><button v-if="e.status === 'running'" @click="act(e, 'stop')">Arrêter</button><button @click="show(e)">Résultat</button></td></tr></tbody></table>
  <div v-if="result" class="card" style="margin-top:12px">
    <b>{{ result.experiment.name }}</b> — <span class="tag" :class="{ ok: result.winner }">{{ result.verdict }}</span>
    <span v-if="result.p_value !== null && result.p_value !== undefined" class="mute"> p = {{ result.p_value.toFixed(3) }}</span>
    <p v-if="result.note" class="mute">{{ result.note }}</p>
    <table v-if="result.variants"><thead><tr><th>Variante</th><th class="n">N</th><th class="n">Vendus</th><th class="n">Taux</th><th class="n">Jours (médiane)</th><th class="n">Vues</th><th class="n">Favoris</th></tr></thead>
      <tbody><tr v-for="v in result.variants" :key="v.name"><td>{{ v.name }}</td><td class="n">{{ v.n }}</td><td class="n">{{ v.sold }}</td><td class="n">{{ Math.round(v.sold_share * 100) }} %</td>
        <td class="n">{{ v.median_days_to_sell ?? "—" }}</td><td class="n">{{ v.avg_views?.toFixed(1) ?? "—" }}</td><td class="n">{{ v.avg_favourites?.toFixed(1) ?? "—" }}</td></tr></tbody></table>
  </div>
  <h2>Régression : qu'est-ce qui accélère la vente ?</h2>
  <button @click="regress">Calculer</button>
  <div v-if="reg" class="card" style="margin-top:8px">
    <span class="tag" :class="{ ok: reg.verdict === 'ok' }">{{ reg.verdict }}</span> <span class="mute">n = {{ reg.n }}<template v-if="reg.r2 !== undefined && reg.r2 !== null"> · R² = {{ reg.r2.toFixed(2) }}</template></span>
    <p v-if="reg.note" class="mute">{{ reg.note }}</p>
    <table v-if="reg.effects"><tbody><tr v-for="(v, k) in reg.effects" :key="k"><td>{{ k }}</td><td class="n" :class="v < 0 ? 'pos' : 'neg'">{{ v.toFixed(3) }} j / unité</td></tr></tbody></table>
    <p v-if="reg.reading" class="mute">{{ reg.reading }}</p>
  </div>
</template>
