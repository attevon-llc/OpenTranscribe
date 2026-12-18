<script lang="ts">
  import UserTableFrame from './UserTableFrame.svelte';

  export let tableClass = '';
</script>

<UserTableFrame {tableClass}>
  <svelte:fragment slot="head"><th>Head</th></svelte:fragment>
  <tr><td>Body</td></tr>
</UserTableFrame>
