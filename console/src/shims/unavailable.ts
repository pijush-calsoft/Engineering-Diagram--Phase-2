// Stand-in for pdfkit and blob-stream in Pascal Editor's vendored source (stage D9, OD-92). Pascal's PDF export
// of a floor plan needs pdfkit, which brings LGPL image libraries; the console does not ship it. The import
// fails with this message, which Pascal's export code reports. The console's own reports (Word, PDF) are
// written by the floor-plan report step.
throw new Error("PDF export from the 3D editor is not available in the console: use the run's report instead");
export {};
