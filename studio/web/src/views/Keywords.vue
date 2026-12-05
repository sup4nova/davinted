<script setup lang="ts">
import { ref } from "vue";
import { attempt, eur, get, runJob, say } from "../api";

const catalog = ref("");
const rows = ref<any[]>([]);
const load = async () => (rows.value = (await attempt(() => get(`keywords?catalog=${Number(catalog.value) || 0}`))) ?? []);
const refresh = async () => {
  say("Calcul lancé");
  if (await attempt(() => runJob("keywords_refresh"), "Mots-clés recalculés")) await load();
};
</script>
<template>
  <h1>Mots-clés</h1>
  <p class="mute">Termes réellement présents dans les annonces qui partent vite, par catégorie. Pour t'aider à rédiger, pas pour bourrer les titres.</p>
  <div class="row"><input v-model="catalog" placeholder="Catégorie id (0 = global)" @keyup.enter="load" /><button @click="load">Voir</button><button @click="refresh">Recalculer</button></div>
  <table style="margin-top:10px"><thead><tr><th>Terme</th><th class="n">Annonces</th><th class="n">Part disparues</th><th class="n">Favoris moy.</th><th class="n">Prix médian</th><th class="n">Score</th></tr></thead>
    <tbody><tr v-for="k in rows" :key="k.term"><td>{{ k.term }}</td><td class="n">{{ k.listings }}</td><td class="n">{{ Math.round(k.gone_share * 100) }} %</td><td class="n">{{ k.avg_favs.toFixed(1) }}</td><td class="n">{{ eur(k.median_price) }}</td><td class="n">{{ k.score.toFixed(2) }}</td></tr></tbody></table>
</template>
