<script setup lang="ts">
import { onMounted, ref } from "vue";
import { attempt, eur, get, runJob, say } from "../api";

const o = ref<any>(null);
const load = async () => (o.value = await attempt(() => get("overview")));
onMounted(load);
const launch = async (kind: string, label: string) => {
  say(`${label} : en file`);
  const r = await attempt(() => runJob(kind), `${label} : terminé`);
  if (r) await load();
};
</script>
<template>
  <h1>Accueil</h1>
  <template v-if="o">
    <div class="grid">
      <div class="card kpi" v-for="s in o.byState" :key="s.state"><b>{{ s.n }}</b><span>{{ s.state }}</span></div>
      <div class="card kpi"><b>{{ o.sales30d.n }}</b><span>ventes 30 j · {{ eur(o.sales30d.revenue) }}</span></div>
      <div class="card kpi"><b>{{ o.llm.calls }}</b><span>appels LLM aujourd'hui</span></div>
      <div class="card kpi"><b>{{ o.pausedMonitors }}</b><span>veilles en pause</span></div>
    </div>
    <p v-if="o.needsReview"><RouterLink to="/revue">{{ o.needsReview }} article(s) à relire →</RouterLink></p>
    <h2>Lancer une tâche</h2>
    <div class="row">
      <button @click="launch('prepare', 'Préparation')">Préparer</button>
      <button @click="launch('publish', 'Publication')">Publier les brouillons</button>
      <button @click="launch('collect_own', 'Mes annonces')">Synchroniser mes annonces</button>
      <button @click="launch('booster_propose', 'Booster')">Proposer des relances</button>
      <button @click="launch('session_check', 'Session')">Tester la session</button>
    </div>
    <h2>Dernières tâches</h2>
    <table><tbody>
      <tr v-for="j in o.jobs" :key="j.id"><td>#{{ j.id }}</td><td>{{ j.kind }}</td>
        <td><span class="tag" :class="{ ok: j.status === 'done', bad: j.status === 'failed' }">{{ j.status }}</span></td>
        <td class="mute">{{ j.result ? JSON.stringify(j.result).slice(0, 120) : "" }}</td></tr>
    </tbody></table>
  </template>
</template>
