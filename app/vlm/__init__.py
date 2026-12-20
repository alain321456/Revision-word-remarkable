"""Local VLM pipeline (Ollama), decoupled by JSON contracts: see docs/pipeline_vlm.md.

s01_extract → manifest.json + slices/*.png ; s02_infer → raw_<model>.json ; s03_postprocess → clean_<model>.json +
plan_<model>.json ; s04_benchmark → benchmark_report.md ; s04_apply_docx → output/<doc>_revise_<model>.docx.
Each stage reads only the previous stage's files: changing model or prompt reruns infer and what follows, nothing else.
"""
