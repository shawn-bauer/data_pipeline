-- A tiny, synthetic subset of the ChEMBL SQLite schema for the WU17 terminology tests: table and
-- column names as in ChEMBL, identifiers made up (CHEMBL92xx), names of public drugs and
-- development codes as they are in the literature. Not ChEMBL data.
CREATE TABLE version (name TEXT, creation_date TEXT, comments TEXT);
INSERT INTO version VALUES ('ChEMBL_99', '2026-11-01', 'synthetic fixture');

CREATE TABLE molecule_dictionary (molregno INTEGER PRIMARY KEY, chembl_id TEXT, pref_name TEXT, max_phase REAL);
INSERT INTO molecule_dictionary VALUES (201, 'CHEMBL9201', 'SOTORASIB', 4.0);
INSERT INTO molecule_dictionary VALUES (202, 'CHEMBL9202', 'ADAGRASIB', 4.0);
INSERT INTO molecule_dictionary VALUES (203, 'CHEMBL9203', 'TRAMETINIB', 4.0);
INSERT INTO molecule_dictionary VALUES (204, 'CHEMBL9204', NULL, 1.0);
INSERT INTO molecule_dictionary VALUES (205, 'CHEMBL9205', NULL, NULL);

CREATE TABLE molecule_synonyms (molregno INTEGER, syn_type TEXT, molsyn_id INTEGER PRIMARY KEY, res_id INTEGER, synonyms TEXT);
INSERT INTO molecule_synonyms VALUES (201, 'RESEARCH_CODE', 1, 1, 'AMG 510');
INSERT INTO molecule_synonyms VALUES (201, 'RESEARCH_CODE', 2, 1, 'AMG-510');
INSERT INTO molecule_synonyms VALUES (201, 'TRADE_NAME', 3, 1, 'Lumakras');
INSERT INTO molecule_synonyms VALUES (201, 'TRADE_NAME', 4, 1, 'Lumykras');
INSERT INTO molecule_synonyms VALUES (202, 'RESEARCH_CODE', 5, 1, 'MRTX849');
INSERT INTO molecule_synonyms VALUES (202, 'RESEARCH_CODE', 6, 1, 'MRTX-849');
INSERT INTO molecule_synonyms VALUES (202, 'TRADE_NAME', 7, 1, 'Krazati');
INSERT INTO molecule_synonyms VALUES (203, 'RESEARCH_CODE', 8, 1, 'GSK1120212');
INSERT INTO molecule_synonyms VALUES (203, 'TRADE_NAME', 9, 1, 'Mekinist');
INSERT INTO molecule_synonyms VALUES (204, 'RESEARCH_CODE', 10, 1, 'D3S-001');
