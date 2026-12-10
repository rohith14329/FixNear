-- Run after confirming the FixNear `users` table is InnoDB and its
-- `user_id` column is INT (the current project database uses this schema).
CREATE TABLE IF NOT EXISTS connected_accounts (
    id INT NOT NULL AUTO_INCREMENT,
    user_id INT NOT NULL,
    provider VARCHAR(20) NOT NULL,
    provider_id VARCHAR(255) NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_connected_accounts_provider_identity (provider, provider_id),
    UNIQUE KEY uq_connected_accounts_user_provider (user_id, provider),
    KEY idx_connected_accounts_user_id (user_id),
    CONSTRAINT chk_connected_accounts_provider
        CHECK (provider IN ('google', 'facebook')),
    CONSTRAINT fk_connected_accounts_user
        FOREIGN KEY (user_id) REFERENCES users (user_id)
        ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
