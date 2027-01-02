import os

# Force English/C locale during test collection and execution so compiled .mo
# catalogs on non-English hosts (e.g. during makepkg build -> check) do not
# break tests asserting English output.
for _var in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG"):
    os.environ[_var] = "C"
