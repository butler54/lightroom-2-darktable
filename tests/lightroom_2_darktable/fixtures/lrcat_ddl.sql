-- Minimal Lightroom catalog schema subset for tests.
-- Real catalog verified against consolidated.lrcat (research R3); this DDL
-- covers only the six tables the qualification joins touch. Seed rows are
-- inserted by tests/lightroom_2_darktable/fixtures.py with temp-tree paths.

CREATE TABLE AgLibraryRootFolder (
    id_local INTEGER PRIMARY KEY,
    absolutePath TEXT NOT NULL
);

CREATE TABLE AgLibraryFolder (
    id_local INTEGER PRIMARY KEY,
    rootFolder INTEGER NOT NULL,
    pathFromRoot TEXT NOT NULL
);

CREATE TABLE AgLibraryFile (
    id_local INTEGER PRIMARY KEY,
    folder INTEGER NOT NULL,
    rootFolder INTEGER NOT NULL,
    idx_filename TEXT NOT NULL
);

CREATE TABLE Adobe_images (
    id_local INTEGER PRIMARY KEY,
    rootFile INTEGER NOT NULL,
    pick REAL NOT NULL DEFAULT 0.0
);

CREATE TABLE AgLibraryCollection (
    id_local INTEGER PRIMARY KEY,
    name TEXT NOT NULL
);

CREATE TABLE AgLibraryCollectionImage (
    id_local INTEGER PRIMARY KEY,
    collection INTEGER NOT NULL,
    image INTEGER NOT NULL
);
