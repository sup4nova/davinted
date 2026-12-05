<script setup lang="ts">
import { onMounted, ref } from "vue";
import { attempt, core, day, eur, get, photoUrl, runJob, say } from "../api";

const rows = ref<any[]>([]), status = ref("proposed");
const KIND: Record<string, string> = { drop_price: "Baisser le prix", relist: "Remettre en ligne (1 fois max)", offer_liker: "Offre aux intéressés" };
const load = async () => (rows.value = (await attempt(() => get(`booster/actions?status=${status.value}`))) ?? []);
onMounted(load);
const decide = async (a: any, d: "approve" | "skip") => {
  await attempt(() => core("POST", `booster/actions/${a.id}/${d}`), d === "approve" ? "Approuvée" : "Ignorée");
  await load();
};
const propose = async () => {
  say("Analyse lancée");
  if (await attempt(() => runJob("booster_propose"), "Propositions à jour")) await load();
};
const execute = async () => {
  say("Exécution lancée (rythme lent, plafond quotidien)");
  if (await attempt(() => runJob("booster_execute", {}, 600_000), "Exécution terminée")) await load();
};
</script>
<template>
  <h1>Booster</h1>
  <p class="mute">Rien ne part sans ton accord. Baisses de prix limitées par le plancher, une seule remise en ligne par article, offres uniquement aux gens qui ont mis en favori.</p>
  <div class="row">
    <select v-model="status" @change="load"><option value="proposed">À valider</option><option value="approved">Approuvées</option><option value="done">Faites</option><option value="failed">Échecs</option><option value="skipped">Ignorées</option></select>
    <button @click="propose">Chercher des propositions</button><button class="primary" @click="execute">Exécuter les approuvées</button>
  </div>
  <table style="margin-top:10px"><thead><tr><th></th><th>Article</th><th>Action</th><th>Pourquoi</th><th class="n">Prix</th><th>Proposée</th><th></th></tr></thead>
    <tbody><tr v-for="a in rows" :key="a.id"><td><img v-if="a.photo" class="thumb" :src="photoUrl(a.photo)" loading="lazy" /></td><td>{{ a.title }}</td>
      <td>{{ KIND[a.kind] ?? a.kind }}<div v-if="a.params?.new_price" class="mute">→ {{ eur(a.params.new_price) }} (plancher {{ eur(a.floor_price) }})</div></td>
      <td class="mute">{{ a.reason }}</td><td class="n">{{ eur(a.price) }}</td><td>{{ day(a.proposed_at) }}</td>
      <td class="row"><template v-if="a.status === 'proposed'"><button class="primary" @click="decide(a, 'approve')">OK</button><button @click="decide(a, 'skip')">Non</button></template>
        <span v-else class="mute">{{ a.result ? JSON.stringify(a.result).slice(0, 60) : a.status }}</span></td></tr></tbody></table>
</template>
