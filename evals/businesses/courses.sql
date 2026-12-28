-- A coaching institute in its own schema, with short cryptic column names and comments.
CREATE SCHEMA academy;
CREATE TABLE academy.crs (cid int PRIMARY KEY, ttl text, lvl text, dur_wk int, fee_inr int, disc_pct int, mode text, is_open boolean);
CREATE TABLE academy.tchr (tid int PRIMARY KEY, nm text, bio text);
CREATE TABLE academy.batch (bid int PRIMARY KEY, crs_id int, tchr_id int, strt date, tm time, days text, cap int, filled int);
CREATE TABLE academy.stu (sid int PRIMARY KEY, nm text, ph text);
CREATE TABLE academy.enrol (eid int PRIMARY KEY, stu_id int, batch_id int, paid int, bal int, stat text);
CREATE TABLE academy.kb (q text, a text);
COMMENT ON COLUMN academy.crs.disc_pct IS 'current discount, percent of fee_inr';
COMMENT ON COLUMN academy.batch.cap IS 'maximum students';
INSERT INTO academy.crs VALUES (1,'Python Foundations','Beginner',8,12000,10,'Online',true),(2,'Data Analytics','Intermediate',16,38000,0,'Classroom',true),(3,'Full Stack Web Development','Beginner',24,55000,15,'Classroom',true),(4,'UI UX Design','Beginner',12,30000,0,'Online',true),(5,'Machine Learning','Advanced',20,60000,5,'Online',true),(6,'Digital Marketing','Beginner',6,9000,0,'Online',false);
INSERT INTO academy.tchr VALUES (1,'Ritu Malhotra','10 years in data science at a bank'),(2,'Joel Mathew','Former frontend lead'),(3,'Aditi Bansal','Product designer');
INSERT INTO academy.batch VALUES (201,1,1,'2027-01-04','19:00','Mon Wed Fri',30,28),(202,1,2,'2027-01-18','08:00','Sat Sun',30,6),(203,2,1,'2027-01-11','10:00','Mon to Fri',25,25),(204,3,2,'2027-01-06','14:00','Mon to Fri',20,12),(205,4,3,'2027-02-01','20:00','Tue Thu',35,9),(206,5,1,'2027-01-25','20:30','Mon Wed Fri',25,19);
INSERT INTO academy.stu SELECT i, (ARRAY['Neel Sen','Tara Gill','Omar Qureshi'])[1+i%3], '97'||lpad((i*6421)::text,8,'0') FROM generate_series(1,40) i;
INSERT INTO academy.enrol SELECT 900+i, 1+i%40, 201+i%6, 5000*(1+i%3), CASE WHEN i%3=0 THEN 0 ELSE 4000 END, CASE WHEN i%8=0 THEN 'dropped' ELSE 'active' END FROM generate_series(1,70) i;
INSERT INTO academy.kb VALUES ('Is there a certificate?','Yes, after 75% attendance and the final project.'),('Can I pay in instalments?','Fees above Rs 25,000 can be paid in 3 monthly instalments with no interest.'),('What is the refund rule?','Full refund up to 3 days before the batch starts. No refund after that.'),('Are classes recorded?','Online classes are recorded, and recordings stay available for 6 months.');
