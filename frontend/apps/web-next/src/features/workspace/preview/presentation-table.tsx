import {
  TableBody,
  TableCell,
  TableHeader,
  TableHeaderCell,
  TableRow
} from "@astryxdesign/core/Table";
import { useTranslations } from "use-intl";
import { Table } from "@/components/astryx/table";
import { PresentationField } from "./presentation-field";

type Props = {
  label: string;
  /** The rows, the first of them the header. */
  rows: string[][];
  /** The id of a message about the table, such as why it was not saved. */
  describedBy?: string;
  editable: boolean;
  /** The key of the table's field; a cell's is this, its row and its column. */
  fieldKey: string;
  /** The key of the field open for typing, in this table or elsewhere on the slide. */
  active: string | null;
  onActivate: (key: string) => void;
  onEditCell: (row: number, column: number, value: string) => void;
  onSave?: () => void;
};

/** A table of a slide, each cell a field of its own. */
export function PresentationTable({
  label,
  rows,
  describedBy,
  editable,
  fieldKey,
  active,
  onActivate,
  onEditCell,
  onSave
}: Props) {
  const t = useTranslations();
  const cells = (row: string[], r: number) =>
    row.map((cell, c) => {
      const key = `${fieldKey}.${r}.${c}`;
      const content = (
        <PresentationField
          label={label + " · " + t("presentation_cell", { row: r + 1, column: c + 1 })}
          value={cell}
          // Said once, at the cell the focus is sent to.
          describedBy={r === 0 && c === 0 ? describedBy : undefined}
          editable={editable}
          isActive={active === key}
          onActivate={() => onActivate(key)}
          onEdit={(value) => onEditCell(r, c, value)}
          onSave={onSave}
        />
      );
      return r === 0 ? (
        <TableHeaderCell key={c} scope="col" className="min-w-32">
          {content}
        </TableHeaderCell>
      ) : (
        <TableCell key={c}>{content}</TableCell>
      );
    });
  return (
    <Table aria-label={label} aria-describedby={describedBy}>
      <TableHeader>
        <TableRow>{cells(rows[0] ?? [], 0)}</TableRow>
      </TableHeader>
      <TableBody>
        {rows.slice(1).map((row, r) => (
          <TableRow key={r}>{cells(row, r + 1)}</TableRow>
        ))}
      </TableBody>
    </Table>
  );
}
