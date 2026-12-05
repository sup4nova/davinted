<script setup lang="ts">
import { onMounted, ref } from "vue";
import { attempt, core, day, eur, get } from "../api";

const d = ref<any>(null);
const f = ref({ kind: "shipping", amount: "", note: "", item_id: "" });
const load = async () => (d.value = await attempt(() => get("costs")));
onMounted(load);
const add = async () => {
  const r = await attempt(() => core("POST", "expenses", {
    kind: f.value.kind, amount: Number(f.value.amount), note: f.value.note || null, item_id: f.value.item_id ? Number(f.value.item_id) : null,
  }), "Dépense ajoutée");
  if (r) { f.value.amount = ""; f.value.note = ""; await load(); }
};
const total = (k: string) => (d.value?.llmDaily ?? []).reduce((a: number, r: any) => a + Number(r[k] ?? 0), 0);
</script>
<template>
  <h1>Coûts</h1>
  <template v-if="d">
    <div class="grid">
      <div class="card kpi"><b>{{ eur(d.stock.cost_in_stock) }}</b><span>immobilisé en stock</span></div>
      <div class="card kpi"><b>{{ eur(d.stock.revenue) }}</b><span>encaissé</span></div>
      <div class="card kpi"><b>{{ total("eur").toFixed(2) }} €</b><span>LLM sur 30 j ({{ total("failures") }} échec(s))</span></div>
      <div class="card kpi"><b>{{ d.perItem.items ? (d.perItem.calls / d.perItem.items).toFixed(2) : "—" }}</b><span>appels de description par article</span></div>
    </div>
    <h2>Appels LLM par jour</h2>
    <table><thead><tr><th>Jour</th><th>Fonction</th><th class="n">Appels</th><th class="n">Tokens in</th><th class="n">cache</th><th class="n">out</th><th class="n">€</th></tr></thead>
      <tbody><tr v-for="(r, i) in d.llmDaily" :key="i"><td>{{ day(r.day) }}</td><td>{{ r.function }}</td><td class="n">{{ r.calls }}</td><td class="n">{{ r.input_tokens }}</td><td class="n">{{ r.cached_tokens }}</td><td class="n">{{ r.output_tokens }}</td><td class="n">{{ r.eur.toFixed(2) }}</td></tr></tbody></table>
    <h2>Dépenses</h2>
    <div class="row">
      <select v-model="f.kind"><option>shipping</option><option>packaging</option><option>fees</option><option>purchase</option><option>other</option></select>
      <input v-model="f.amount" type="number" step="0.01" placeholder="Montant €" /><input v-model="f.item_id" placeholder="Article id (optionnel)" size="12" /><input v-model="f.note" placeholder="Note" />
      <button class="primary" :disabled="!f.amount" @click="add">Ajouter</button>
    </div>
    <table style="margin-top:8px"><tbody><tr v-for="e in d.expenses" :key="e.kind"><td>{{ e.kind }}</td><td class="n">{{ e.n }}</td><td class="n">{{ eur(e.total) }}</td></tr></tbody></table>
  </template>
</template>
