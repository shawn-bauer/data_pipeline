-- A tiny, synthetic subset of the ChEMBL SQLite schema (table and column names as in ChEMBL;
-- identifiers and values are made up) for the WU16 extractor tests. Not ChEMBL data.
CREATE TABLE version (name TEXT, creation_date TEXT, comments TEXT);
INSERT INTO version VALUES ('ChEMBL_99', '2026-11-01', 'synthetic fixture');

CREATE TABLE target_dictionary (tid INTEGER PRIMARY KEY, chembl_id TEXT, pref_name TEXT);
CREATE TABLE target_components (tid INTEGER, component_id INTEGER);
CREATE TABLE component_sequences (component_id INTEGER PRIMARY KEY, accession TEXT);
INSERT INTO target_dictionary VALUES (1, 'CHEMBL_T1', 'GTPase KRas');
INSERT INTO target_dictionary VALUES (2, 'CHEMBL_T2', 'Mitogen-activated protein kinase 1');
INSERT INTO target_dictionary VALUES (3, 'CHEMBL_T3', 'GTPase Kras (mouse)');
INSERT INTO target_components VALUES (1, 10);
INSERT INTO target_components VALUES (2, 20);
INSERT INTO target_components VALUES (3, 30);
INSERT INTO component_sequences VALUES (10, 'P01116');
INSERT INTO component_sequences VALUES (20, 'P28482');
INSERT INTO component_sequences VALUES (30, 'P32883');

CREATE TABLE molecule_dictionary (molregno INTEGER PRIMARY KEY, chembl_id TEXT, pref_name TEXT, max_phase REAL);
INSERT INTO molecule_dictionary VALUES (101, 'CHEMBL9001', 'SYNTHOCIB', 4.0);
INSERT INTO molecule_dictionary VALUES (102, 'CHEMBL9002', NULL, 1.0);
INSERT INTO molecule_dictionary VALUES (103, 'CHEMBL9003', 'MEKINIB', 4.0);
INSERT INTO molecule_dictionary VALUES (104, 'CHEMBL9004', 'EARLYMOL', 0.5);

CREATE TABLE drug_mechanism (mec_id INTEGER PRIMARY KEY, molregno INTEGER, tid INTEGER, action_type TEXT, mechanism_of_action TEXT);
INSERT INTO drug_mechanism VALUES (1, 101, 1, 'INHIBITOR', 'GTPase KRas inhibitor');
INSERT INTO drug_mechanism VALUES (2, 103, 2, 'INHIBITOR', 'MAP kinase ERK2 inhibitor');

CREATE TABLE docs (doc_id INTEGER PRIMARY KEY, chembl_id TEXT, doi TEXT, pubmed_id INTEGER, year INTEGER);
INSERT INTO docs VALUES (1, 'CHEMBL_D1', '10.0000/fixture.100001', 100001, 2021);
INSERT INTO docs VALUES (2, 'CHEMBL_D2', NULL, 100005, 2015);
INSERT INTO docs VALUES (3, 'CHEMBL_D3', '10.0000/other', 777, 2020);

CREATE TABLE assays (assay_id INTEGER PRIMARY KEY, tid INTEGER, doc_id INTEGER);
INSERT INTO assays VALUES (1, 1, 1);
INSERT INTO assays VALUES (2, 3, 2);
INSERT INTO assays VALUES (3, 2, 3);

CREATE TABLE activities (activity_id INTEGER PRIMARY KEY, assay_id INTEGER, molregno INTEGER, doc_id INTEGER);
INSERT INTO activities VALUES (1, 1, 101, 1);
INSERT INTO activities VALUES (2, 1, 102, 1);
INSERT INTO activities VALUES (3, 1, 101, 1);
INSERT INTO activities VALUES (4, 2, 104, 2);
INSERT INTO activities VALUES (5, 3, 103, 3);
