CREATE DATABASE IF NOT EXISTS replybot;

USE replybot;

CREATE TABLE
    IF NOT EXISTS sender_accounts (
        acc_id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
        email VARCHAR(320) NOT NULL,
        pass VARCHAR(255),
        recovery VARCHAR(320),
        last_microsoft_email_id VARCHAR(255),
    ) ENGINE = InnoDB;

CREATE TABLE
    IF NOT EXISTS chat_data (
        email_id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
        microsoft_email_id VARCHAR(255),
        date_time DATETIME,
        to_ VARCHAR(320),
        from_ VARCHAR(320),
        text LONGTEXT
    ) ENGINE = InnoDB;

CREATE TABLE
    IF NOT EXISTS recipients (
        recipient_id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
        email VARCHAR(320) NOT NULL,
        recipient_website VARCHAR(255),
        mail_provider VARCHAR(100),
        recipient_name VARCHAR(255),
        recipient_language VARCHAR(100),
        recipient_location VARCHAR(255),
        recipient_industry VARCHAR(255),
        contacted BOOLEAN DEFAULT FALSE,
        last_contacted DATETIME DEFAULT NULL,
        contact_email VARCHAR(320) DEFAULT NULL,
    ) ENGINE = InnoDB;

CREATE TABLE
    IF NOT EXISTS CONTENT (
        content_id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
        content_subject VARCHAR(255),
        content_text LONGTEXT,
        content_language VARCHAR(100),
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP
    ) ENGINE = InnoDB;