-- Run once against the FixNear database to enable the delete-account OTP.
-- This only expands the allowed OTP purpose values; existing OTP rows remain.
ALTER TABLE account_otp
    MODIFY COLUMN purpose ENUM('deactivate', 'reactivate', 'delete') NOT NULL;
