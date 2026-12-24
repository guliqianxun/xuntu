import { readFileSync } from 'node:fs';

// The PDF reader is one feature spread over these modules. Tests that execute its real
// functions and effects look them up by name across the whole set, not in a single file.
export const pdfReaderSource = [
  'PaperReader.tsx',
  'ReaderShell.tsx',
  'useSelectionGloss.ts',
  'useAnnotationWorkspace.ts',
  'useMachineTextLayout.ts',
  'usePdfGuideBridge.ts',
  'pdf-annotation-commands.ts',
]
  .map((name) => readFileSync(new URL(`../src/reader/${name}`, import.meta.url), 'utf8'))
  .join('\n');
