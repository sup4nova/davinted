export const routes = [
  { path: "/", name: "Accueil", component: () => import("./views/Overview.vue") },
  { path: "/stock", name: "Stock", component: () => import("./views/Stock.vue") },
  { path: "/revue", name: "Revue", component: () => import("./views/Review.vue") },
  { path: "/performance", name: "Performance", component: () => import("./views/Performance.vue") },
  { path: "/marche", name: "Marché", component: () => import("./views/Market.vue") },
  { path: "/mots-cles", name: "Mots-clés", component: () => import("./views/Keywords.vue") },
  { path: "/lab", name: "Lab", component: () => import("./views/Lab.vue") },
  { path: "/booster", name: "Booster", component: () => import("./views/Booster.vue") },
  { path: "/couts", name: "Coûts", component: () => import("./views/Costs.vue") },
  { path: "/sourcing", name: "Sourcing", component: () => import("./views/Sourcing.vue") },
];
