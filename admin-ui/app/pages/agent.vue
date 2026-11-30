<script setup lang="ts">
import { renderAgent } from '../legacy/js/view_agent.js'
import { useLegacyView } from '../composables/useLegacyView'

const { container } = useLegacyView(renderAgent)
</script>

<template>
  <div ref="container" id="view" />
</template>
