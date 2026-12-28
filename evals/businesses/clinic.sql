-- A clinic chain: declared keys, unusual link names, several rows per person.
CREATE TABLE branches (branch_code text PRIMARY KEY, area text, city text, opens time, closes time, sunday_open boolean, contact text);
CREATE TABLE specialities (spec_id serial PRIMARY KEY, title text);
CREATE TABLE doctors (doc_code text PRIMARY KEY, name text, spec_id int REFERENCES specialities, years_experience int, consult_fee numeric(8,2), languages text[], on_leave_until date);
CREATE TABLE doctor_slots (slot_id serial PRIMARY KEY, seen_by text, held_at text REFERENCES branches, weekday text, start_time time, end_time time);
CREATE TABLE lab_tests (test_id serial PRIMARY KEY, test_name text, price numeric(8,2), fasting_required boolean, report_hours int, home_collection boolean);
CREATE TABLE patients (patient_id int PRIMARY KEY, full_name text, phone text, dob date);
CREATE TABLE appointments (appt_no int PRIMARY KEY, patient_id int REFERENCES patients, doc_code text REFERENCES doctors, branch_code text REFERENCES branches, appt_at timestamp, state text, fee_paid numeric(8,2));
CREATE TABLE faqs (topic text, body text);
INSERT INTO branches VALUES ('BR-IND','Indiranagar','Bengaluru','08:00','20:00',true,'080-5550-1001'),('BR-HSR','HSR Layout','Bengaluru','09:00','21:00',false,'080-5550-1002'),('BR-POW','Powai','Mumbai','08:30','20:30',true,'022-5550-2001');
INSERT INTO specialities(title) VALUES ('Dermatology'),('Paediatrics'),('Cardiology'),('Orthopaedics');
INSERT INTO doctors VALUES ('DOC-01','Dr Kavya Rao',1,12,900,'{English,Kannada,Hindi}',NULL),('DOC-02','Dr Imran Sheikh',2,8,700,'{English,Hindi}',NULL),('DOC-03','Dr Leela Menon',3,21,1500,'{English,Malayalam}','2027-01-15'),('DOC-04','Dr Arjun Pillai',1,5,600,'{English,Hindi}',NULL),('DOC-05','Dr Sneha Kulkarni',2,15,850,'{English,Marathi}',NULL);
INSERT INTO doctor_slots(seen_by,held_at,weekday,start_time,end_time) VALUES ('DOC-01','BR-IND','Monday','10:00','13:00'),('DOC-01','BR-HSR','Thursday','17:00','20:00'),('DOC-02','BR-IND','Tuesday','09:00','12:00'),('DOC-02','BR-IND','Saturday','10:00','14:00'),('DOC-03','BR-POW','Wednesday','11:00','14:00'),('DOC-04','BR-HSR','Monday','09:30','12:30'),('DOC-04','BR-POW','Friday','15:00','18:00'),('DOC-05','BR-POW','Saturday','09:00','12:00');
INSERT INTO lab_tests(test_name,price,fasting_required,report_hours,home_collection) VALUES ('Complete Blood Count',350,false,12,true),('Lipid Profile',800,true,24,true),('HbA1c',550,false,24,true),('Thyroid Profile (T3 T4 TSH)',650,false,24,true),('Vitamin D',1400,false,48,true),('Chest X-Ray',500,false,4,false);
INSERT INTO patients SELECT i, (ARRAY['Rohan Das','Anita Shah','Vikram Nair','Pooja Iyer','Sameer Khan'])[1+i%5]||' '||i, '98'||lpad((i*7919)::text,8,'0'), date '1970-01-01'+i*137 FROM generate_series(1,90) i;
INSERT INTO appointments SELECT 7000+i, 1+(i*7)%90, 'DOC-0'||(1+i%5), (ARRAY['BR-IND','BR-HSR','BR-POW'])[1+i%3], timestamp '2026-11-01 10:00'+i*interval '9 hours', CASE WHEN i%9=0 THEN 'cancelled' WHEN i<150 THEN 'completed' ELSE 'booked' END, (ARRAY[900,700,1500,600,850])[1+i%5] FROM generate_series(1,240) i;
INSERT INTO faqs VALUES ('Cancellation','Appointments can be cancelled free of charge up to 4 hours before the slot. Later cancellations lose 50% of the fee.'),('Home collection','Samples are collected at home between 6 AM and 11 AM. The visit costs Rs 150, and is free for bills above Rs 1,000.'),('Payment','We accept UPI, cards and cash. Insurance is cashless with Star Health and HDFC Ergo only.'),('Follow-up','A follow-up visit within 7 days of the consultation is free.');
-- Awkward on purpose: an enum, a range, a point, JSON, an endless date, an empty table, a view with one broken column, and a dead view.
CREATE TYPE room_kind AS ENUM ('general', 'private', 'intensive care');
CREATE TABLE "Ward-Rooms" ("Room#" text PRIMARY KEY, kind room_kind, branch text, "₹/night" numeric(8,2), beds_free int, spot point, bookable daterange, extras jsonb, valid_to date);
INSERT INTO "Ward-Rooms" VALUES ('GW-1','general','BR-IND',1200,7,'(1,2)','[2026-01-01,)','{"attendant_bed":false}','infinity'),('PR-1','private','BR-IND',4500,2,'(1,3)','[2026-01-01,)','{"attendant_bed":true}','infinity'),('PR-2','private','BR-POW',5200,0,'(4,3)','[2026-01-01,)','{"attendant_bed":true}','infinity'),('IC-1','intensive care','BR-POW',12000,1,'(4,4)','[2026-01-01,)',NULL,'infinity');
CREATE TABLE visitor_log (id serial, visitor text, seen_at timestamptz);
CREATE VIEW doctor_ratio AS SELECT name, consult_fee / (years_experience - years_experience) AS fee_ratio FROM doctors;
CREATE VIEW dead_feed AS SELECT ('x' || doc_code)::int AS n FROM doctors;
