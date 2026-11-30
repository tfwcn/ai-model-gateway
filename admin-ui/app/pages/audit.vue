<script setup lang="ts">
import { renderAudit } from '../legacy/js/view_audit.js'
import { useLegacyView } from '../composables/useLegacyView'

const { container } = useLegacyView(renderAudit)
</script>

<template>
  <div ref="container" id="view" />
</template>
