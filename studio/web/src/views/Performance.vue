<script setup lang="ts">
import { onMounted, ref } from "vue";
import { attempt, day, eur, get, photoUrl } from "../api";

const d = ref<any>(null);
onMounted(async () => (d.value = await attempt(() => get("performance"))));
const pct = (a: number, b: number) => (b ? Math.round((a / b) * 100) : 0);
const maxRev = (rows: any[]) => Math.max(1, ...rows.map((r) => r.revenue));
</script>
<template>
  <h1>Performance</h1>
  <template v-if="d">
    <div class="grid">
      <div class="card kpi"><b>{{ d.summary.published }}</b><span>publiés</span></div>
      <div class="card kpi"><b>{{ d.summary.sold }} ({{ pct(d.summary.sold, d.summary.published) }} %)</b><span>vendus</span></div>
      <div class="card kpi"><b>{{ eur(d.summary.revenue) }}</b><span>chiffre d'affaires</span></div>
      <div class="card kpi"><b>{{ eur(d.summary.revenue - d.summary.cost_of_sold) }}</b><span>marge sur ventes</span></div>
      <div class="card kpi"><b>{{ d.summary.avg_days_to_sell.toFixed(1) }} j</b><span>délai moyen de vente</span></div>
    </div>
    <h2>Par semaine</h2>
    <table><tbody><tr v-for="w in d.weekly" :key="w.week"><td>{{ day(w.week) }}</td><td class="n">{{ w.sold }} vente(s)</td><td class="n">{{ eur(w.revenue) }}</td>
      <td style="width:40%"><div class="bar"><i :style="{ width: (w.revenue / maxRev(d.weekly)) * 100 + '%' }" /></div></td></tr></tbody></table>
    <h2>Par marque</h2>
    <table><thead><tr><th>Marque</th><th class="n">Publiés</th><th class="n">Vendus</th><th class="n">Taux</th><th class="n">Jours</th><th class="n">CA</th></tr></thead>
      <tbody><tr v-for="b in d.byBrand" :key="b.brand"><td>{{ b.brand }}</td><td class="n">{{ b.published }}</td><td class="n">{{ b.sold }}</td><td class="n">{{ pct(b.sold, b.published) }} %</td><td class="n">{{ b.days.toFixed(1) }}</td><td class="n">{{ eur(b.revenue) }}</td></tr></tbody></table>
    <h2>Par catégorie</h2>
    <table><thead><tr><th>Catégorie</th><th class="n">Publiés</th><th class="n">Vendus</th><th class="n">CA</th></tr></thead>
      <tbody><tr v-for="c in d.byCategory" :key="c.category"><td>{{ c.category }}</td><td class="n">{{ c.published }}</td><td class="n">{{ c.sold }}</td><td class="n">{{ eur(c.revenue) }}</td></tr></tbody></table>
    <h2>En ligne, du plus ancien au plus récent</h2>
    <table><thead><tr><th></th><th>Article</th><th class="n">Prix</th><th class="n">Âge</th><th class="n">Vues</th><th class="n">Favoris</th></tr></thead>
      <tbody><tr v-for="i in d.live" :key="i.id"><td><img v-if="i.photo" class="thumb" :src="photoUrl(i.photo)" loading="lazy" /></td><td>{{ i.title }}</td>
        <td class="n">{{ eur(i.price) }}</td><td class="n" :class="{ neg: i.age_days >= 30 }">{{ i.age_days }} j</td><td class="n">{{ i.views ?? "—" }}</td><td class="n">{{ i.favourites ?? "—" }}</td></tr></tbody></table>
  </template>
</template>
