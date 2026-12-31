"""Local library ingestion (V0.4, ADR-033): discover an educational video collection in a user-selected directory,
propose episode numbers and video/transcript pairs, register the confirmed collection in one step, prepare it
deterministically and keep it in sync as files are added. Original files are only read, never copied, renamed,
moved or written."""
