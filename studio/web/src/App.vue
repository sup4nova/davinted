<script setup lang="ts">
import { toast } from "./api";
import { routes } from "./router";
</script>
<template>
  <nav><RouterLink v-for="r in routes" :key="r.path" :to="r.path">{{ r.name }}</RouterLink></nav>
  <main><RouterView /></main>
  <div v-if="toast" class="toast" :class="{ bad: toast.bad }">{{ toast.text }}</div>
</template>
