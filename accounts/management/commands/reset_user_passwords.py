import csv
import secrets
import string
from django.core.management.base import BaseCommand
from django.contrib.auth import get_user_model

class Command(BaseCommand):
    help = 'Generate strong random passwords for all users, set them, and save to a CSV for admin reference.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--length', type=int, default=12,
            help='Length of generated passwords (default 12).'
        )
        parser.add_argument(
            '--output', default='scratch/password_reset.csv',
            help='Path to output CSV file containing (username,email,password).'
        )

    def handle(self, *args, **options):
        User = get_user_model()
        length = options['length']
        output_path = options['output']

        # Ensure output directory exists
        import os
        os.makedirs(os.path.dirname(output_path), exist_ok=True)

        alphabet = string.ascii_letters + string.digits + string.punctuation
        # Remove characters that can be confusing in passwords
        alphabet = alphabet.replace('"', '').replace("'", '').replace('`', '')

        with open(output_path, 'w', newline='') as csvfile:
            writer = csv.writer(csvfile)
            writer.writerow(['username', 'email', 'new_password'])
            for user in User.objects.all():
                # Generate a random password
                password = ''.join(secrets.choice(alphabet) for _ in range(length))
                # Set the password (hashes it)
                user.set_password(password)
                user.save(update_fields=['password'])
                writer.writerow([user.get_username(), getattr(user, 'email', ''), password])
        self.stdout.write(self.style.SUCCESS(f'Passwords reset for {User.objects.count()} users. CSV saved to {output_path}'))
