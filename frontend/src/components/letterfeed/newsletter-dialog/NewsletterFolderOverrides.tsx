import { Checkbox } from "@/components/ui/checkbox"
import { Label } from "@/components/ui/label"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import type { NewsletterFormData } from "./types"

export interface NewsletterFolderOverridesProps {
  formData: Pick<
    NewsletterFormData,
    "search_folder" | "move_to_folder" | "keep_in_folder" | "mark_as_read"
  >
  folderOptions: string[]
  disabled: boolean
  onUpdate: (patch: Partial<NewsletterFormData>) => void
}

export function NewsletterFolderOverrides({
  formData,
  folderOptions,
  disabled,
  onUpdate,
}: NewsletterFolderOverridesProps) {
  return (
    <>
      <div className="space-y-2">
        <Label htmlFor="search_folder">Folder to Search</Label>
        <Select
          value={formData.search_folder || "None"}
          onValueChange={(value) => onUpdate({ search_folder: value === "None" ? "" : value })}
          disabled={disabled}
        >
          <SelectTrigger id="search_folder">
            <SelectValue placeholder="Select folder or leave empty" />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="None">Default (use global setting)</SelectItem>
            {folderOptions.map((folder) => (
              <SelectItem key={folder} value={folder}>
                {folder}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>

      <div className="space-y-2">
        <Label htmlFor="move_to_folder">Move To Folder</Label>
        <Select
          value={formData.move_to_folder || "None"}
          onValueChange={(value) => onUpdate({ move_to_folder: value === "None" ? "" : value })}
          disabled={disabled || formData.keep_in_folder}
        >
          <SelectTrigger id="move_to_folder">
            <SelectValue placeholder="Select folder or leave empty" />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="None">Default (use global setting)</SelectItem>
            {folderOptions.map((folder) => (
              <SelectItem key={folder} value={folder}>
                {folder}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>

      <div className="flex items-center space-x-2">
        <Checkbox
          id="keep-in-folder"
          checked={formData.keep_in_folder}
          onCheckedChange={(checked) => onUpdate({ keep_in_folder: Boolean(checked) })}
          disabled={disabled}
        />
        <Label htmlFor="keep-in-folder">
          Keep in search folder (do not archive/move)
        </Label>
      </div>

      <div className="space-y-2">
        <Label htmlFor="mark_as_read">Mark as Read</Label>
        <Select
          value={formData.mark_as_read}
          onValueChange={(value) => {
            if (value === "default" || value === "true" || value === "false") {
              onUpdate({ mark_as_read: value })
            }
          }}
          disabled={disabled}
        >
          <SelectTrigger id="mark_as_read">
            <SelectValue placeholder="Default (use global setting)" />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="default">Default (use global setting)</SelectItem>
            <SelectItem value="true">Always mark as read</SelectItem>
            <SelectItem value="false">Leave unread</SelectItem>
          </SelectContent>
        </Select>
      </div>
    </>
  )
}
