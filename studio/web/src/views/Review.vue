<script setup lang="ts">
import { onMounted, onUnmounted, ref } from "vue";
import { attempt, core, eur, get, photoUrl, say } from "../api";

const queue = ref<any[]>([]);
const pending = ref<Record<number, number>>({}); // item id -> seconds left before the approval is really sent
const timers: Record<number, ReturnType<typeof setInterval>> = {};
const load = async () => (queue.value = (await attempt(() => get("review/queue"))) ?? []);
onMounted(load);
onUnmounted(() => Object.values(timers).forEach(clearInterval));

const edit = async (it: any, field: string, value: unknown) => {
  const r = await attempt(() => core("PATCH", `items/${it.id}`, { changes: { [field]: value } }), "Enregistré");
  if (r) await load();
};
// Approval is delayed 3 s so a mis-click can be undone before the item goes to the publish queue.
const approve = (it: any) => {
  pending.value[it.id] = 3;
  timers[it.id] = setInterval(async () => {
    pending.value[it.id] -= 1;
    if (pending.value[it.id] > 0) return;
    clearInterval(timers[it.id]);
    delete pending.value[it.id];
    await attempt(() => core("POST", `items/${it.id}/approve`), "Approuvé");
    await load();
  }, 1000);
};
const undo = (it: any) => {
  clearInterval(timers[it.id]);
  delete pending.value[it.id];
  say("Annulé");
};
const reject = async (it: any) => {
  const reason = prompt("Raison du rejet (optionnel)") ?? undefined;
  await attempt(() => core("POST", `items/${it.id}/reject`, { reason }), "Rejeté");
  await load();
};
const reprepare = async (it: any) => {
  await attempt(() => core("POST", `items/${it.id}/reprepare`), "Remis en préparation");
  await load();
};
const num = (e: Event) => Number((e.target as HTMLInputElement).value);
const txt = (e: Event) => (e.target as HTMLInputElement).value;
</script>
<template>
  <h1>Revue <span class="mute">{{ queue.length }} article(s)</span></h1>
  <p v-if="!queue.length" class="mute">Rien à relire.</p>
  <div v-for="it in queue" :key="it.id" class="card" style="margin-bottom:12px">
    <div class="row">
      <span class="tag" :class="it.state === 'NEEDS_REVIEW' ? 'warn' : 'ok'">{{ it.state }}</span>
      <span class="mute">{{ it.label }} · confiance {{ it.confidence ?? "?" }} · prix {{ it.price_source }}</span>
    </div>
    <div class="photos" style="margin:8px 0"><img v-for="p in it.photos" :key="p" :src="photoUrl(p)" loading="lazy" /></div>
    <div v-if="it.review_reasons?.length"><span v-for="r in it.review_reasons" :key="r" class="tag warn" style="margin-right:4px">{{ r }}</span></div>
    <p v-for="qq in it.questions ?? []" :key="qq" class="mute">❓ {{ qq }}</p>
    <label>Titre <input style="width:100%" :value="it.title" @change="edit(it, 'title', txt($event))" /></label>
    <label>Description <textarea :value="it.description" @change="edit(it, 'description', txt($event))" /></label>
    <div class="row">
      <label>Prix <input type="number" step="0.5" :value="it.price" @change="edit(it, 'price', num($event))" /></label>
      <label>Plancher <input type="number" step="0.5" :value="it.floor_price" @change="edit(it, 'floor_price', num($event))" /></label>
      <span class="mute">{{ it.category_path }} · {{ it.brand_title ?? "sans marque" }}</span>
      <span v-if="it.enrichment?.price" class="mute">Vinted conseille {{ eur(it.enrichment.price.min) }}–{{ eur(it.enrichment.price.max) }}</span>
    </div>
    <div class="row" style="margin-top:8px">
      <button v-if="!pending[it.id]" class="primary" @click="approve(it)">Approuver</button>
      <button v-else @click="undo(it)">Annuler ({{ pending[it.id] }})</button>
      <button @click="reprepare(it)">Refaire la préparation</button>
      <button class="danger" @click="reject(it)">Rejeter</button>
    </div>
  </div>
</template>
