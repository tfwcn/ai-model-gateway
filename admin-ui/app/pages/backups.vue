<script setup lang="ts">
import { renderBackups } from '../legacy/js/view_backups.js'
import { useLegacyView } from '../composables/useLegacyView'

const { container } = useLegacyView(renderBackups)
</script>

<template>
  <div ref="container" id="view" />
</template>
