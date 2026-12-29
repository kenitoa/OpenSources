package store

import (
	"context"
	"database/sql"
	"errors"
	"strings"
	"time"

	"dotger.local/os/internal/domain"
	"dotger.local/os/internal/security"
)

func (s *Store) ProjectCount(ctx context.Context, actor domain.User) (int, error) {
	var count int
	query := "SELECT COUNT(*) FROM projects"
	var args []any
	if !domain.CanAdmin(actor.Role) {
		query += " WHERE owner_id=?"
		args = append(args, actor.ID)
	}
	err := s.db.QueryRowContext(ctx, query, args...).Scan(&count)
	return count, err
}

func (s *Store) Projects(ctx context.Context, actor domain.User, limit, offset int) ([]domain.Project, error) {
	return s.SearchProjects(ctx, actor, limit, offset, "")
}

func (s *Store) SearchProjects(ctx context.Context, actor domain.User, limit, offset int, search string) ([]domain.Project, error) {
	query := "SELECT id,name,description,owner_id,created_at,updated_at FROM projects WHERE 1=1"
	var args []any
	if !domain.CanAdmin(actor.Role) {
		query += " AND owner_id=?"
		args = append(args, actor.ID)
	}
	if search != "" {
		query += " AND instr(lower(id||' '||name||' '||description),lower(?))>0"
		args = append(args, search)
	}
	query += " ORDER BY created_at DESC,id LIMIT ? OFFSET ?"
	args = append(args, limit, offset)
	rows, err := s.db.QueryContext(ctx, query, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	items := []domain.Project{}
	for rows.Next() {
		var p domain.Project
		var created, updated int64
		if err := rows.Scan(&p.ID, &p.Name, &p.Description, &p.OwnerID, &created, &updated); err != nil {
			return nil, err
		}
		p.CreatedAt = time.Unix(created, 0).UTC()
		p.UpdatedAt = time.Unix(updated, 0).UTC()
		items = append(items, p)
	}
	return items, rows.Err()
}

func (s *Store) Project(ctx context.Context, actor domain.User, id string) (domain.Project, error) {
	var p domain.Project
	var created, updated int64
	err := s.db.QueryRowContext(ctx, "SELECT id,name,description,owner_id,created_at,updated_at FROM projects WHERE id=?", id).Scan(&p.ID, &p.Name, &p.Description, &p.OwnerID, &created, &updated)
	if errors.Is(err, sql.ErrNoRows) {
		return p, ErrNotFound
	}
	if err != nil {
		return p, err
	}
	if p.OwnerID != actor.ID && !domain.CanAdmin(actor.Role) {
		return domain.Project{}, ErrNotFound
	}
	p.CreatedAt = time.Unix(created, 0).UTC()
	p.UpdatedAt = time.Unix(updated, 0).UTC()
	return p, nil
}

func (s *Store) CreateProject(ctx context.Context, actor domain.User, name, description string, now time.Time) (domain.Project, error) {
	if !domain.CanOperate(actor.Role) {
		return domain.Project{}, ErrForbidden
	}
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return domain.Project{}, err
	}
	defer tx.Rollback()
	p := domain.Project{ID: security.ID(), Name: name, Description: description, OwnerID: actor.ID, CreatedAt: now, UpdatedAt: now}
	_, err = tx.ExecContext(ctx, "INSERT INTO projects(id,name,description,owner_id,created_at,updated_at) VALUES(?,?,?,?,?,?)", p.ID, p.Name, p.Description, p.OwnerID, now.Unix(), now.Unix())
	if err != nil {
		if strings.Contains(err.Error(), "UNIQUE constraint") {
			return p, ErrConflict
		}
		return p, err
	}
	if err = audit(ctx, tx, actor.ID, "project.create", p.ID, "succeeded", now); err != nil {
		return p, err
	}
	return p, tx.Commit()
}

func (s *Store) UpdateProject(ctx context.Context, actor domain.User, id, name, description string, now time.Time) (domain.Project, error) {
	if !domain.CanOperate(actor.Role) {
		return domain.Project{}, ErrForbidden
	}
	p, err := s.Project(ctx, actor, id)
	if err != nil {
		return p, err
	}
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return p, err
	}
	defer tx.Rollback()
	result, err := tx.ExecContext(ctx, "UPDATE projects SET name=?,description=?,updated_at=? WHERE id=? AND owner_id=?", name, description, now.Unix(), id, p.OwnerID)
	if err != nil {
		if strings.Contains(err.Error(), "UNIQUE constraint") {
			return p, ErrConflict
		}
		return p, err
	}
	if count, _ := result.RowsAffected(); count != 1 {
		return p, ErrNotFound
	}
	if err = audit(ctx, tx, actor.ID, "project.update", id, "succeeded", now); err != nil {
		return p, err
	}
	p.Name = name
	p.Description = description
	p.UpdatedAt = now
	return p, tx.Commit()
}

func (s *Store) DeleteProject(ctx context.Context, actor domain.User, id string, now time.Time) error {
	if !domain.CanOperate(actor.Role) {
		return ErrForbidden
	}
	p, err := s.Project(ctx, actor, id)
	if err != nil {
		return err
	}
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer tx.Rollback()
	result, err := tx.ExecContext(ctx, "DELETE FROM projects WHERE id=? AND owner_id=?", id, p.OwnerID)
	if err != nil {
		if strings.Contains(err.Error(), "FOREIGN KEY constraint") {
			return ErrConflict
		}
		return err
	}
	if count, _ := result.RowsAffected(); count != 1 {
		return ErrNotFound
	}
	if err = audit(ctx, tx, actor.ID, "project.delete", id, "succeeded", now); err != nil {
		return err
	}
	return tx.Commit()
}
