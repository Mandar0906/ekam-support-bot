-- A salon chain: amounts in paise, numeric status codes explained in another table, soft deletes, JSON, a view.
CREATE TABLE lookup_codes(domain text, code int, meaning text, PRIMARY KEY(domain, code));
INSERT INTO lookup_codes VALUES ('appt',1,'Booked'),('appt',2,'Completed'),('appt',3,'Cancelled by client'),('appt',4,'No show'),
 ('gender',1,'Women'),('gender',2,'Men'),('gender',3,'Everyone');
CREATE TABLE "Outlet"("outletId" int PRIMARY KEY, "displayName" text, locality text, city text, "openFrom" time, "openTill" time, "closedOn" text, amenities jsonb);
INSERT INTO "Outlet" VALUES (1,'Tara Salon Alipore','Alipore','Kolkata','10:00','20:00',NULL,'{"wifi":true,"parking":false,"wheelchair_access":true}'),
 (2,'Tara Salon Salt Lake','Salt Lake','Kolkata','09:30','19:30','Monday','{"wifi":true,"parking":true,"wheelchair_access":false}'),
 (3,'Tara Salon Kankarbagh','Kankarbagh','Patna','10:00','19:00','Tuesday','{"wifi":false,"parking":true}');
CREATE TABLE "ServiceMenu"("svcId" int PRIMARY KEY, title text, "groupName" text, "forGender" int, "durationMin" int, "pricePaise" int, "memberPricePaise" int, deleted_at timestamp);
INSERT INTO "ServiceMenu" VALUES (10,'Classic Haircut','Hair',2,30,35000,30000,NULL),(11,'Layer Cut','Hair',1,45,80000,70000,NULL),
 (12,'Keratin Treatment','Hair',3,180,549900,499900,NULL),(13,'Global Hair Colour','Hair',3,120,349900,319900,NULL),
 (14,'Fruit Facial','Skin',3,60,99900,89900,NULL),(15,'Gold Facial','Skin',1,75,179900,159900,NULL),
 (16,'Budget Trim','Hair',3,15,15000,15000,'2026-06-30 10:00'),(17,'Classic Manicure','Nails',3,40,60000,52000,NULL),(18,'Gel Manicure','Nails',1,60,120000,105000,NULL),
 (19,'Bridal Makeup','Makeup',1,150,1500000,1350000,NULL);
CREATE TABLE "OutletService"("outletRef" int, "svcRef" int);
INSERT INTO "OutletService" SELECT o,s FROM generate_series(1,3) o, generate_series(10,19) s WHERE NOT (o=3 AND s IN (12,19)) AND NOT (o=2 AND s=18);
CREATE TABLE staff_master(emp_code text PRIMARY KEY, nm text, speciality text, works_at int, yrs_exp int, weekly_off text, salary_paise int);
INSERT INTO staff_master VALUES ('E01','Rukhsana Khatun','Hair',1,12,'Wednesday',4500000),('E02','Bikash Dutta','Hair',1,5,'Thursday',2800000),
 ('E03','Moumita Sen','Makeup',2,9,'Monday',5200000),('E04','Anjali Kumari','Skin',3,4,'Tuesday',2400000),('E05','Pooja Shaw','Nails',2,3,'Friday',2200000);
CREATE TABLE client(client_no int PRIMARY KEY, nm text, phone text, is_member boolean);
INSERT INTO client SELECT g, (ARRAY['Riya','Sohini','Arnab','Kabir','Neel','Tanvi'])[1+g%6]||' '||(ARRAY['Paul','Ghosh','Sinha','Das','Roy'])[1+g%5], '98300'||(10000+g*37), g%3=0 FROM generate_series(1,40) g;
CREATE TABLE appt(ref_no int PRIMARY KEY, client_no int, outlet_no int, svc_no int, emp text, slot timestamp, st int, paid_paise int);
INSERT INTO appt SELECT 3000+g, 1+g%40, 1+g%3, (ARRAY[10,11,13,14,17])[1+g%5], 'E0'||(1+g%5), timestamp '2026-12-01 10:00'+(g*7||' hours')::interval, CASE WHEN g<80 THEN 2 WHEN g%9=0 THEN 3 ELSE 1 END, 50000+g*100 FROM generate_series(1,120) g;
CREATE TABLE "houseRules"(id int, topic text, body text);
INSERT INTO "houseRules" VALUES (1,'Cancellation','Cancel or reschedule free up to 4 hours before the slot. Later than that, 50% of the service price is charged.'),
 (2,'Membership','Membership costs Rs 1,999 a year and gives member prices on every service.'),(3,'Late arrival','We hold a slot for 15 minutes.'),
 (4,'Bridal','Bridal Makeup needs a 25% advance. A trial session costs Rs 2,500.'),(5,'Patch test','Hair colour clients need a patch test 24 hours before.');
CREATE VIEW active_services AS SELECT "svcId", title, "groupName", "pricePaise"/100.0 AS price_rupees FROM "ServiceMenu" WHERE deleted_at IS NULL;
