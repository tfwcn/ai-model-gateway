<script setup lang="ts">
import { renderUsers } from '../legacy/js/view_users.js'
import { useLegacyView } from '../composables/useLegacyView'

const { container } = useLegacyView(renderUsers)
</script>

<template>
  <div ref="container" id="view" />
</template>
