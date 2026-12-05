<script setup lang="ts">
import { onMounted, ref, watch } from "vue";
import { attempt, core, day, eur, get, photoUrl } from "../api";

const list = ref<any[]>([]);
const state = ref(""), q = ref(""), location = ref("");
const open = ref<any>(null);
const STATES = ["DETECTED", "GROUPED", "PREPARING", "NEEDS_REVIEW", "READY", "APPROVED", "PUBLISHING", "DRAFTED", "PUBLISHED", "SOLD", "WITHDRAWN", "PAUSED", "ERROR"];
const load = async () => {
  const p = new URLSearchParams();
  if (state.value) p.set("state", state.value);
  if (q.value) p.set("q", q.value);
  if (location.value) p.set("location", location.value);
  list.value = (await attempt(() => get(`items?${p}`))) ?? [];
};
onMounted(load);
watch([state], load);
const show = async (id: number) => (open.value = await attempt(() => get(`items/${id}`)));
const save = async (field: "cost" | "location", v: string) => {
  if (!open.value) return;
  await attempt(() => core("PATCH", `items/${open.value.item.id}`, { changes: { [field]: field === "cost" ? Number(v) : v } }), "Enregistré");
  await load();
};
const withdraw = async (id: number) => {
  await attempt(() => core("POST", `items/${id}/withdraw`), "Retiré");
  open.value = null;
  await load();
};
</script>
<template>
  <h1>Stock</h1>
  <div class="row">
    <select v-model="state"><option value="">Tous les états</option><option v-for="s in STATES" :key="s">{{ s }}</option></select>
    <input v-model="q" placeholder="Recherche" @keyup.enter="load" />
    <input v-model="location" placeholder="Emplacement" @keyup.enter="load" />
    <button @click="load">Filtrer</button><span class="mute">{{ list.length }} article(s)</span>
  </div>
  <table style="margin-top:10px">
    <thead><tr><th></th><th>Article</th><th>État</th><th>Emplacement</th><th class="n">Prix</th><th class="n">Coût</th><th class="n">Marge</th><th>Publié</th></tr></thead>
    <tbody>
      <tr v-for="i in list" :key="i.id" @click="show(i.id)" style="cursor:pointer">
        <td><img v-if="i.photo" class="thumb" :src="photoUrl(i.photo)" loading="lazy" /></td>
        <td>{{ i.title || i.label }}<div class="mute">{{ i.brand_title }} {{ i.category_path }}</div></td>
        <td><span class="tag">{{ i.state }}</span></td><td>{{ i.location || "—" }}</td>
        <td class="n">{{ eur(i.sold_price ?? i.price) }}</td><td class="n">{{ eur(i.cost) }}</td>
        <td class="n" :class="i.margin === null ? '' : i.margin >= 0 ? 'pos' : 'neg'">{{ eur(i.margin) }}</td>
        <td>{{ day(i.published_at) }}</td>
      </tr>
    </tbody>
  </table>
  <div v-if="open" class="card" style="margin-top:12px">
    <div class="row"><b>{{ open.item.title || open.item.label }}</b><button @click="open = null">Fermer</button></div>
    <div class="photos"><img v-for="p in open.photos" :key="p.id" :src="photoUrl(p.id)" /></div>
    <div class="row" style="margin-top:8px">
      <label>Coût <input type="number" step="0.01" :value="open.item.cost" @change="save('cost', ($event.target as HTMLInputElement).value)" /></label>
      <label>Emplacement <input :value="open.item.location" @change="save('location', ($event.target as HTMLInputElement).value)" /></label>
      <button v-if="['PUBLISHED','DRAFTED'].includes(open.item.state)" class="danger" @click="withdraw(open.item.id)">Retirer</button>
    </div>
    <h2>Historique</h2>
    <table><tbody><tr v-for="e in open.events" :key="e.id"><td class="mute">{{ day(e.ts) }}</td><td>{{ e.kind }}</td><td class="mute">{{ JSON.stringify(e.detail ?? {}).slice(0, 140) }}</td></tr></tbody></table>
  </div>
</template>
