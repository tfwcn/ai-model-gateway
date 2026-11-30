<script setup lang="ts">
import { renderUsage } from '../legacy/js/view_usage.js'
import { useLegacyView } from '../composables/useLegacyView'

const { container } = useLegacyView(renderUsage)
</script>

<template>
  <div ref="container" id="view" />
</template>
