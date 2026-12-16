/** One row of a {@link PickList}: `key` is what the checked list holds. */
export interface PickItem {
  key: string
  label: string
  color?: string
  hint?: string
  group?: string
}
