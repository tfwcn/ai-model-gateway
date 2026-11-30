<script setup lang="ts">
import { renderConfig } from '../legacy/js/view_config.js'
import { useLegacyView } from '../composables/useLegacyView'

const { container } = useLegacyView(renderConfig)
</script>

<template>
  <div ref="container" id="view" />
</template>
