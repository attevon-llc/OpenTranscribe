<script lang="ts">
  import UserRow from './UserRow.svelte';
  import type { TableUser } from '$lib/users/userTypes';

  export let currentUser: TableUser;
  export let roleLabels: Record<string, string> = {};
  export let onRoleChange: (userId: string, event: Event) => void = () => {};
</script>

<table>
  <tbody>
    <UserRow {currentUser} {roleLabels} {onRoleChange}>
      <span slot="actions" data-testid="actions">actions</span>
    </UserRow>
  </tbody>
</table>
